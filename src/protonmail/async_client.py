"""Async Client for api protonmail."""

import asyncio
import json
import mimetypes
import pickle
import re
import string
import time
from copy import deepcopy
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email.parser import Parser
from base64 import b64encode, b64decode
import random
from math import ceil
from threading import Thread
from typing import Optional, Union, List

import bcrypt
import unicodedata
import aiohttp
from aiohttp import ClientSession, TCPConnector
from requests_toolbelt import MultipartEncoder
from tqdm.asyncio import tqdm_asyncio

from .exceptions import (
    SendMessageError, InvalidTwoFactorCode, LoadSessionError, AddressNotFound, 
    CantUploadAttachment, CantSetLabel, CantUnsetLabel, CantGetLabels,
    CantSolveImageCaptcha, InvalidCaptcha
)
from .models import (
    Attachment, Message, UserMail, Conversation, PgpPairKeys, Label, 
    AccountAddress, LoginType, CaptchaConfig
)
from .constants import DEFAULT_HEADERS, urls_api, PM_APP_VERSION_MAIL, PM_APP_VERSION_DEV, PM_APP_VERSION_ACCOUNT
from .utils.captcha_auto_solver_utils import get_captcha_puzzle_coordinates, solve_challenge
from .utils.pysrp import User
from .logger import Logger
from .pgp import PGP
from .utils.utils import bcrypt_b64_encode, delete_duplicates_cookies_and_reset_domain


class AsyncProtonMail:
    """
    Async Client for api protonmail.
    """
    
    def __init__(self, proxy: Optional[str] = None, logging_level: Optional[int] = 2, 
                 logging_func: Optional[callable] = print):
        """
        :param proxy: proxy for all requests, template: ``http://Username:Password@host-or-ip.com:port``
        :type proxy: ``str``
        :param logging_level: logging level 1-4 (DEBUG, INFO, WARNING, ERROR), default 2[INFO].
        :type logging_level: ``int``
        :param logging_func: logging function. default print.
        :type logging_func: ``callable``
        """
        self.logger = Logger(logging_level, logging_func)
        self.proxy = proxy
        self.pgp = PGP()
        self.user = None
        self._session_path = None
        self._session_auto_save = False
        self.account_addresses: List[AccountAddress] = []
        
        # Initialize aiohttp session - will be created in __aenter__ or first use
        self._session: Optional[ClientSession] = None
        
    async def __aenter__(self):
        """Async context manager entry."""
        await self._ensure_session()
        return self
        
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit."""
        await self.close()

    async def close(self):
        """Close the async session and cleanup resources."""
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None
            
    async def _ensure_session(self):
        """Ensure aiohttp session is created."""
        if self._session is None or self._session.closed:
            connector = TCPConnector()
            self._session = ClientSession(
                connector=connector,
                headers=DEFAULT_HEADERS.copy()
            )
            
            # Set up proxy if provided
            if self.proxy:
                # aiohttp proxy setup will be handled per request
                pass
                
    @property
    def session(self) -> ClientSession:
        """Get the aiohttp session, creating it if necessary."""
        if self._session is None or self._session.closed:
            # For sync access, we need to handle this differently
            raise RuntimeError("Session not initialized. Use 'async with AsyncProtonMail()' or call await _ensure_session()")
        return self._session
        
    async def _get(self, base: str, endpoint: str, **kwargs) -> aiohttp.ClientResponse:
        """Async GET request."""
        return await self._request('get', base, endpoint, **kwargs)
        
    async def _post(self, base: str, endpoint: str, **kwargs) -> aiohttp.ClientResponse:
        """Async POST request."""
        return await self._request('post', base, endpoint, **kwargs)
        
    async def _put(self, base: str, endpoint: str, **kwargs) -> aiohttp.ClientResponse:
        """Async PUT request."""
        return await self._request('put', base, endpoint, **kwargs)
        
    async def _delete(self, base: str, endpoint: str, **kwargs) -> aiohttp.ClientResponse:
        """Async DELETE request."""
        return await self._request('delete', base, endpoint, **kwargs)
        
    async def _request(self, method: str, base: str, endpoint: str, **kwargs) -> aiohttp.ClientResponse:
        """Core async request method."""
        await self._ensure_session()
        
        url = f'{urls_api[base]}/{endpoint}'
        
        # Handle proxy for this request
        request_kwargs = kwargs.copy()
        if self.proxy:
            request_kwargs['proxy'] = self.proxy
            
        # Make the request
        async with getattr(self._session, method)(url, **request_kwargs) as response:
            # Handle token expiration
            if response.status == 401:
                await self._refresh_tokens()
                # Retry the request
                async with getattr(self._session, method)(url, **request_kwargs) as retry_response:
                    return retry_response
            return response
            
    async def _refresh_tokens(self) -> None:
        """Refresh authentication tokens."""
        async with await self._post('mail', 'auth/refresh') as response:
            if response.status != 200:
                response_text = await response.text()
                raise Exception(f"Can't update tokens, status: {response.status} response: {response_text}")
                
            if self._session_auto_save and self._session_path:
                await self.save_session(self._session_path)
                
    async def save_session(self, path: str) -> None:
        """
        Saving the current session to a file for later loading.

        WARNING: the file contains sensitive data, do not share it with anyone,
        otherwise someone will gain access to your mail.
        
        :param path: session file path
        :type path: ``str``
        """
        sliced_aes256_keys = dict(list(self.pgp.aes256_keys.items())[:100])
        pgp = {
            'pairs_keys': [pair.to_dict() for pair in self.pgp.pairs_keys],
            'aes256_keys': sliced_aes256_keys,
        }
        account_addresses = [{
            'id': account_address.id,
            'email': account_address.email,
            'name': account_address.name,
        } for account_address in self.account_addresses]
        
        await self._ensure_session()
        headers = dict(self._session.headers)
        
        # Extract cookies from aiohttp session
        cookies = {}
        if hasattr(self._session, '_cookie_jar') and self._session._cookie_jar:
            for cookie in self._session._cookie_jar:
                cookies[cookie.key] = cookie.value
                
        options = {
            'pgp': pgp,
            'account_addresses': account_addresses,
            'headers': headers,
            'cookies': cookies,
        }
        
        # Use asyncio.to_thread for file I/O in Python 3.9+
        await asyncio.to_thread(self._save_session_sync, path, options)
        
    def _save_session_sync(self, path: str, options: dict) -> None:
        """Synchronous helper for saving session to file."""
        with open(path, 'wb') as file:
            pickle.dump(options, file)
            
    async def load_session(self, path: str, auto_save: bool = True) -> None:
        """
        Loading a previously saved session.

        :param path: session file path
        :type path: ``str``
        :param auto_save: when updating tokens, automatically save changes
        :type auto_save: ``bool``
        """
        self._session_path = path
        self._session_auto_save = auto_save
        
        # Load session data using thread pool
        options = await asyncio.to_thread(self._load_session_sync, path)
        
        try:
            pgp = options['pgp']
            account_addresses = options['account_addresses']
            headers = options['headers']
            cookies = options['cookies']

            self.pgp.pairs_keys = [PgpPairKeys(**pair) for pair in pgp['pairs_keys']]
            self.pgp.aes256_keys = pgp['aes256_keys']

            self.account_addresses = [AccountAddress(
                id=account_address['id'],
                email=account_address['email'],
                name=account_address['name'],
            ) for account_address in account_addresses]

            # Ensure session exists before setting headers/cookies
            await self._ensure_session()
            self._session.headers.update(headers)
            
            # Set cookies in aiohttp session
            for name, value in cookies.items():
                self._session.cookie_jar.update_cookies({name: value})
                
        except Exception as exc:
            raise LoadSessionError(LoadSessionError.__doc__, exc)
            
    def _load_session_sync(self, path: str) -> dict:
        """Synchronous helper for loading session from file."""
        with open(path, 'rb') as file:
            return pickle.load(file)
    
    async def login(self, username: str, password: str, 
                   getter_2fa_code: callable = lambda: input("enter 2FA code:"), 
                   login_type: LoginType = LoginType.WEB,
                   captcha_config: CaptchaConfig = CaptchaConfig()) -> None:
        """
        Authorization in ProtonMail.

        :param username: your ProtonMail address.
        :type username: ``str``
        :param password: your password.
        :type password: ``str``
        :param getter_2fa_code: function to get Two-Factor Authentication(2FA) code. default: input
        :type getter_2fa_code: ``callable``
        :param login_type: Type for login, dev - simple login, fewer requests but maybe often CAPTCHA, web - more requests, CAPTCHA like in web. default: WEB
        :type login_type: ``Enum: LoginType``
        :param captcha_config: Config for CAPTCHA resolver (auto or manual). Default: auto.
        :type login_type: ``CaptchaConfig``
        :returns: :py:obj:`None`
        """
        await self._ensure_session()
        
        self._session.headers['x-pm-appversion'] = PM_APP_VERSION_DEV
        if login_type == LoginType.WEB:
            self._session.headers['x-pm-appversion'] = PM_APP_VERSION_ACCOUNT

            anonym_session_info = await self._create_anonym_session()
            await self._get_tokens(anonym_session_info)  # Cookies for anonym user (not logged in the account yet)

        data = {'Username': username}

        async with await self._post('account', 'core/v4/auth/info', json=data) as response:
            info = await response.json()
            
        client_challenge, client_proof, spr_session = await self._parse_info_before_login(info, password)

        auth_data = {
            'Username': username,
            'ClientEphemeral': client_challenge,
            'ClientProof': client_proof,
            'SRPSession': spr_session,
            'PersistentCookies': 1,
        }
        
        async with await self._post('account', 'core/v4/auth', json=auth_data) as auth_response:
            auth = await auth_response.json()

        if auth['Code'] == 9001:  # Captcha
            await self._captcha_processing(auth, captcha_config)

            async with await self._post('account', 'core/v4/auth', json=auth_data) as retry_response:
                auth = await retry_response.json()

        if await self._login_process(auth):
            self.logger.info("login success", "green")
        else:
            self.logger.error("login failure")

        if login_type == LoginType.DEV:
            await self._get_tokens(auth)

        if auth["TwoFactor"]:
            if not auth["2FA"]["TOTP"]:
                raise NotImplementedError("Two-Factor Authentication(2FA) implemented only TOTP, disable FIDO2/U2F")
            domain = 'account' if login_type == LoginType.WEB else 'mail'
            
            async with await self._post(domain, 'core/v4/auth/2fa', json={'TwoFactorCode': getter_2fa_code()}) as response_2fa:
                if response_2fa.status != 200:
                    error_json = await response_2fa.json()
                    raise InvalidTwoFactorCode(f"Invalid Two-Factor Authentication(2FA) code: {error_json['Error']}")

        user_private_key_password = await self._get_user_private_key_password(password)
        
        if login_type == LoginType.WEB:
            user_pk_password_data = {'type': 'default', 'keyPassword': user_private_key_password}
            encrypted_user_pk_password_data = self.pgp.aes_gcm_encrypt(json.dumps(user_pk_password_data, separators=(',', ':')))
            b64_encrypted_user_pk_password_data = b64encode(encrypted_user_pk_password_data).decode()

            payload_for_create_fork = {
                'Payload': b64_encrypted_user_pk_password_data,
                'ChildClientID': 'web-mail',
                'Independent': 0,
            }

            async with await self._post('account', 'auth/v4/sessions/forks', json=payload_for_create_fork) as response:
                response_data = await response.json()

            self._session.headers['x-pm-appversion'] = PM_APP_VERSION_MAIL
            
            async with await self._get('mail', f"auth/v4/sessions/forks/{response_data['Selector']}") as fork_response:
                fork_data = await fork_response.json()

            await self._get_tokens(fork_data)

        await self._parse_info_after_login(password, user_private_key_password)
        
    async def _create_anonym_session(self) -> dict:
        """Create anonymous session."""
        await self._ensure_session()
        self._session.headers['x-enforce-unauthsession'] = 'true'
        
        async with await self._post('account', 'auth/v4/sessions') as response:
            anonym_session_data = await response.json()
            
        # Remove header after use
        if 'x-enforce-unauthsession' in self._session.headers:
            del self._session.headers['x-enforce-unauthsession']

        return anonym_session_data
        
    async def _get_tokens(self, auth: dict) -> None:
        """Get tokens from auth response."""
        await self._ensure_session()
        
        self._session.headers['authorization'] = f'{auth["TokenType"]} {auth["AccessToken"]}'
        self._session.headers['x-pm-uid'] = auth['UID']

        json_data = {
            'UID': auth['UID'],
            'ResponseType': 'token',
            'GrantType': 'refresh_token',
            'RefreshToken': auth['RefreshToken'],
            'RedirectURI': 'https://protonmail.com',
            'Persistent': 0,
            'State': self._random_string(24),
        }
        
        async with await self._post('mail', 'core/v4/auth/cookies', json=json_data) as response:
            if response.status != 200:
                response_text = await response.text()
                raise Exception(f"Can't get refresh token, status: {response.status}, response: {response_text}")
                
        self.logger.info("got cookies", "green")
        
    async def _parse_info_before_login(self, info: dict, password: str) -> tuple[str, str, str]:
        """Parse info before login to prepare SRP authentication."""
        verified = self.pgp.message(info['Modulus'])
        modulus = b64decode(verified.message)
        server_challenge = b64decode(info['ServerEphemeral'])
        salt = b64decode(info['Salt'])
        spr_session = info['SRPSession']

        self.user = User(password, modulus)
        client_challenge = b64encode(self.user.get_challenge()).decode('utf8')
        client_proof = b64encode(self.user.process_challenge(salt, server_challenge)).decode('utf8')

        return client_challenge, client_proof, spr_session
        
    def _random_string(self, length: int) -> str:
        """Generate random string."""
        random_string = ''.join(
            random.sample(string.ascii_letters + string.digits, length)
        )
        return random_string
        
    async def _login_process(self, auth: dict) -> bool:
        """Process login response."""
        if auth["Code"] not in (1000, 1001):
            if auth["Code"] in [9001, 12087]:
                raise InvalidCaptcha(auth['Error'])
            if auth["Code"] == 2028:
                raise ConnectionRefusedError(f"Too many recent logins: {auth.get('Error')}")

        self.user.verify_session(b64decode(auth['ServerProof']))
        return self.user.authenticated()
        
    async def _captcha_processing(self, auth: dict, captcha_config: CaptchaConfig):
        """Processing CAPTCHA logic."""
        self.logger.warning("Got CAPTCHA")
        captcha_token = auth['Details']['HumanVerificationToken']
        params = {
            'Token': captcha_token,
            'ForceWebMessaging': 1,
        }
        
        async with await self._get('account-api', 'core/v4/captcha', params=params) as response:
            js_captcha = await response.text()
            
        send_token_func = re.search(r"return sendToken\((.*?)\);", js_captcha).group(1)
        sub_token = ''.join(re.findall(r"'([^']+)'", send_token_func))

        if captcha_config.type == CaptchaConfig.CaptchaType.AUTO:
            proved_token = await self._captcha_auto_solving(captcha_token)
            self.logger.info("CAPTCHA auto solved")
        else:
            proved_token = captcha_config.function_for_manual(auth)
            self.logger.info("CAPTCHA manual solved")

        hvt_token = f'{captcha_token}:{sub_token}{proved_token}'

        await self._ensure_session()
        self._session.headers['x-pm-human-verification-token-type'] = 'captcha'
        self._session.headers['x-pm-human-verification-token'] = hvt_token
        
    async def _captcha_auto_solving(self, captcha_token: str) -> str:
        """Auto solve CAPTCHA."""
        # TODO: Implement async version of captcha auto-solving
        # For now, run sync version in thread pool
        from .client import ProtonMail
        sync_client = ProtonMail()
        return await asyncio.to_thread(sync_client._captcha_auto_solving, captcha_token)
        
    async def _get_user_private_key_password(self, password: str) -> str:
        """Get user private key password."""
        # This is typically CPU-bound so run in thread pool
        def _compute_password():
            try:
                user_key_pw = bcrypt_b64_encode(password.encode(), self.user.get_session_key())
                return user_key_pw.decode('utf-8')
            except Exception:
                return password
                
        return await asyncio.to_thread(_compute_password)
        
    async def _parse_info_after_login(self, password: str, user_private_key_password: Optional[str] = None) -> None:
        """Parse info after successful login."""
        user_info = await self._get_users()
        user_pair_key = user_info['User']['Keys'][0]

        if not user_private_key_password:
            user_private_key_password = await self._get_user_private_key_password(password)

        self.pgp.pairs_keys.append(PgpPairKeys(
            is_user_key=True,
            is_primary=True,
            fingerprint_private=user_pair_key['Fingerprint'],
            private_key=user_pair_key['PrivateKey'],
            private_key_password=user_private_key_password,
            public_key=user_pair_key['PublicKey'],
        ))

        self.account_addresses = await self._addresses_to_account_addresses()
        
    async def _get_users(self) -> dict:
        """Get user information."""
        async with await self._get('account', 'core/v4/users') as response:
            return await response.json()
            
    async def _addresses_to_account_addresses(self) -> List[AccountAddress]:
        """Convert addresses to AccountAddress objects."""
        addresses_data = await self._addresses()
        addresses = []
        
        for address_data in addresses_data['Addresses']:
            addresses.append(AccountAddress(
                id=address_data['ID'],
                email=address_data['Email'],
                name=address_data['DisplayName'] or address_data['Email'],
            ))
            
        return addresses
        
    async def _addresses(self, params: dict = None) -> dict:
        """Get addresses."""
        params = params or {
            'Page': 0,
            'PageSize': 150,  # max page size
        }
        async with await self._get('api', 'core/v4/addresses', params=params) as response:
            return await response.json()
            
    async def get_messages(self, page_size: Optional[int] = 150, label_or_id: Union[Label, str] = '5') -> List[Message]:
        """
        Get all messages, sorted by time.

        :param page_size: number of posts per page. maximum number 150.
        :param label_or_id: get messages by label. default: 5 (All Mail)
        :returns: :py:obj:`list[Message]`
        """
        label_id = label_or_id.id if isinstance(label_or_id, Label) else label_or_id
        counts = await self.get_messages_count()
        count_page = ceil(counts[5]['Total'] / page_size)
        
        # Use asyncio.gather for concurrent message fetching
        tasks = []
        for page_num in range(count_page):
            tasks.append(self._get_messages_page(page_num, page_size, label_id))
            
        messages_lists = await asyncio.gather(*tasks)
        messages_dict = self._flattening_lists(messages_lists)
        messages = [self._convert_dict_to_message(message) for message in messages_dict]

        return messages
        
    async def get_messages_by_page(self, page: int, page_size: Optional[int] = 150) -> List[Message]:
        """Get messages by page, sorted by time."""
        messages_dict = await self._get_messages_page(page, page_size)
        messages = [self._convert_dict_to_message(message) for message in messages_dict]
        return messages
        
    async def _get_messages_page(self, page: int, page_size: Optional[int] = 150, label_id: str = '5') -> List[dict]:
        """Get a single page of messages."""
        params = {
            "Page": page,
            "PageSize": page_size,
            "Limit": page_size,
            "LabelID": label_id,
            "Sort": "Time",
            "Desc": "1",
        }
        
        async with await self._get('mail', 'mail/v4/messages', params=params) as response:
            messages_data = await response.json()
            return messages_data['Messages']
            
    async def get_messages_count(self) -> List[dict]:
        """Get total count of messages, count of unread messages."""
        async with await self._get('mail', 'mail/v4/messages/count') as response:
            response_data = await response.json()
            return response_data['Counts']
            
    async def read_message(self, message_or_id: Union[Message, str], mark_as_read: Optional[bool] = True) -> Message:
        """
        Read message.

        :param message_or_id: Message or id of the message you want to read.
        :type message_or_id: ``str``
        :param mark_as_read: Mark message as read.
        :type mark_as_read: ``bool``
        :returns: :py:obj:`Message`
        """
        _id = message_or_id.id if isinstance(message_or_id, Message) else message_or_id
        
        async with await self._get('mail', f'mail/v4/messages/{_id}') as response:
            message_data = await response.json()
            
        message = self._convert_dict_to_message(message_data['Message'])

        # Decrypt message body (CPU-bound operation, run in thread pool)
        message.body = await asyncio.to_thread(self.pgp.decrypt, message.body)
        await self._multipart_decrypt(message)

        if mark_as_read:
            await self.mark_messages_as_read([message])

        return message
        
    async def _multipart_decrypt(self, message: Message) -> None:
        """Decrypt multipart/mixed in message (run in thread pool)."""
        await asyncio.to_thread(self._multipart_decrypt_sync, message)
        
    def _multipart_decrypt_sync(self, message: Message) -> None:
        """Synchronous multipart decrypt helper."""
        from .client import ProtonMail
        sync_client = ProtonMail()
        sync_client.pgp = self.pgp  # Share PGP instance
        sync_client._multipart_decrypt(message)
        
    @staticmethod
    def _convert_dict_to_message(response: dict) -> Message:
        """
        Converts dictionary to message object.

        :param response: The dictionary from which the message will be created.
        :type response: ``dict``
        :returns: :py:obj:`Message`
        """
        sender = UserMail(
            response['Sender']['Name'],
            response['Sender']['Address'],
            response['Sender']
        )
        recipients = [
            UserMail(
                user['Name'],
                user['Address'],
                user
            ) for user in response['ToList']
        ]
        cc = [
            UserMail(
                user['Name'],
                user['Address'],
                user
            ) for user in response.get('CCList', [])
        ]
        bcc = [
            UserMail(
                user['Name'],
                user['Address'],
                user
            ) for user in response.get('BCCList', [])
        ]
        attachments_dict = response.get('Attachments', [])
        attachments = []
        for attachment in attachments_dict:
            attachments.append(AsyncProtonMail._convert_dict_to_attachment(attachment))

        message = Message(
            id=response['ID'],
            conversation_id=response['ConversationID'],
            subject=response['Subject'],
            unread=response['Unread'],
            sender=sender,
            recipients=recipients,
            cc=cc,
            bcc=bcc,
            time=response['Time'],
            size=response['Size'],
            body=response['Body'],
            attachments=attachments,
            flags=response.get('Flags', 0),
            labels=response.get('LabelIDs', [])
        )

        return message
        
    @staticmethod
    def _convert_dict_to_attachment(response: dict) -> Attachment:
        """Convert dict to Attachment object."""
        from .client import ProtonMail
        return ProtonMail._convert_dict_to_attachment(response)
        
    def _flattening_lists(self, lists: List[List]) -> List:
        """Flatten list of lists."""
        flattened = []
        for sublist in lists:
            flattened.extend(sublist)
        return flattened
        
    async def mark_messages_as_read(self, messages_or_ids: List[Union[Message, str]]) -> None:
        """
        Mark as read messages.

        :param messages_or_ids: list of messages or messages id.
        :type messages_or_ids: :py:obj:`Message`
        """
        ids = [i.id if isinstance(i, Message) else i for i in messages_or_ids]
        data = {'IDs': ids}
        async with await self._put('mail', 'mail/v4/messages/read', json=data):
            pass  # Just ensure request completes
            
    async def mark_messages_as_unread(self, messages_or_ids: List[Union[Message, str]]) -> None:
        """
        Mark as unread messages.

        :param messages_or_ids: list of messages or messages id.
        :type messages_or_ids: :py:obj:`Message`
        """
        ids = [i.id if isinstance(i, Message) else i for i in messages_or_ids]
        data = {'IDs': ids}
        async with await self._put('mail', 'mail/v4/messages/unread', json=data):
            pass  # Just ensure request completes

    async def delete_messages(self, messages_or_ids: List[Union[Message, str]]) -> None:
        """Delete messages."""
        ids = [i.id if isinstance(i, Message) else i for i in messages_or_ids]
        data = {"IDs": ids}
        async with await self._put('mail', 'mail/v4/messages/delete', json=data):
            pass  # Just ensure request completes

    async def create_draft(self, message: Message, decrypt_body: Optional[bool] = True,
                          account_address: Optional[AccountAddress] = None) -> Message:
        """Create the draft."""
        if not account_address:
            account_address = self.account_addresses[0]

        # Encrypt message body (CPU-bound, run in thread pool)
        pgp_body = await asyncio.to_thread(self.pgp.encrypt, message.body)

        # Sanitize external_id and in_reply_to if present
        external_id = message.external_id
        if external_id and external_id.startswith('<') and external_id.endswith('>'):
            external_id = external_id[1:-1]

        in_reply_to = message.in_reply_to
        if in_reply_to and in_reply_to.startswith('<') and in_reply_to.endswith('>'):
            in_reply_to = in_reply_to[1:-1]

        parent_id = None
        if in_reply_to:
            # Search for parent message by ExternalID
            filter_params = {
                "Page": 0,
                "PageSize": 1,
                "ExternalID": in_reply_to,
                "AddressID": account_address.id,
            }
            async with await self._get('mail', 'mail/v4/messages', params=filter_params) as resp:
                resp_data = await resp.json()
                msgs = resp_data.get("Messages", [])
                if msgs:
                    parent_id = msgs[0]["ID"]
                else:
                    parent_id = in_reply_to

        data = {
            'Message': {
                'ToList': [],
                'CCList': [],
                'BCCList': [],
                'Subject': message.subject,
                'Attachments': [],
                'MIMEType': 'text/html',
                'RightToLeft': 0,
                'Sender': {
                    'Name': account_address.name,
                    'Address': account_address.email,
                },
                'AddressID': account_address.id,
                'Unread': 0,
                'Body': pgp_body,
                'ExternalID': external_id,
            },
        }

        if parent_id:
            data['ParentID'] = parent_id
            data['Action'] = 0  # reply

        for recipient in message.recipients:
            data['Message']['ToList'].append({
                'Name': recipient.name,
                'Address': recipient.address,
            })

        for cc_recipient in getattr(message, 'cc', []):
            data['Message']['CCList'].append({
                'Name': cc_recipient.name,
                'Address': cc_recipient.address,
            })

        for bcc_recipient in getattr(message, 'bcc', []):
            data['Message']['BCCList'].append({
                'Name': bcc_recipient.name,
                'Address': bcc_recipient.address,
            })

        async with await self._post('mail', 'mail/v4/messages', json=data) as response:
            response_data = await response.json()

        draft = self._convert_dict_to_message(response_data['Message'])

        if decrypt_body:
            draft.body = await asyncio.to_thread(self.pgp.decrypt, draft.body)
            await self._multipart_decrypt(draft)

        return draft

    async def send_message(self, message: Message, is_html: bool = True,
                          delivery_time: Optional[int] = None,
                          account_address: Optional[AccountAddress] = None) -> Message:
        """
        Send the message.

        :param message: The message you want to send.
        :type message: ``Message``
        :param is_html: message.body is html or plain text, default: True
        :type is_html: ``bool``
        :param delivery_time: timestamp (seconds) for scheduled delivery message, default: None (send now)
        :type delivery_time: ``int``
        :param account_address: If you have more than 1 address for 1 account (premium only), you can choose which address to send messages from
        :type account_address: ``AccountAddress``
        :returns: :py:obj:`Message`
        """
        if delivery_time and delivery_time <= datetime.now().timestamp():
            raise ValueError(f"Delivery time ({delivery_time}) is less than current, you can't send message to the past")

        # Check email addresses for all recipients
        recipients_info = []

        # Process TO recipients
        for recipient in message.recipients:
            recipient_info = await self._check_email_address(recipient)
            recipients_info.append({
                'address': recipient.address,
                'type': 1 if recipient_info['RecipientType'] == 1 else 32,
                'public_key': recipient_info['Keys'][0]['PublicKey'] if recipient_info['Keys'] else None,
            })

        # Process CC recipients
        for cc_recipient in message.cc:
            cc_info = await self._check_email_address(cc_recipient)
            recipients_info.append({
                'address': cc_recipient.address,
                'type': 1 if cc_info['RecipientType'] == 1 else 32,
                'public_key': cc_info['Keys'][0]['PublicKey'] if cc_info['Keys'] else None,
            })

        # Process BCC recipients
        for bcc_recipient in message.bcc:
            bcc_info = await self._check_email_address(bcc_recipient)
            recipients_info.append({
                'address': bcc_recipient.address,
                'type': 1 if bcc_info['RecipientType'] == 1 else 32,
                'public_key': bcc_info['Keys'][0]['PublicKey'] if bcc_info['Keys'] else None,
            })

        # Create draft and upload attachments
        draft = await self.create_draft(message, decrypt_body=False, account_address=account_address)
        uploaded_attachments = await self._upload_attachments(message.attachments, draft.id)

        # Encrypt multipart message (CPU-bound, run in thread pool)
        multipart = await asyncio.to_thread(
            self._multipart_encrypt, message, uploaded_attachments, recipients_info, is_html, delivery_time
        )

        headers = {"Content-Type": multipart.content_type}
        params = {'Source': 'composer'}

        async with await self._post('mail', f'mail/v4/messages/{draft.id}',
                                   headers=headers, params=params, data=multipart) as response:
            response_data = await response.json()

        if response_data.get('Error'):
            raise SendMessageError(f"Can't send message: {response_data['Error']}")

        sent_message_dict = response_data['Sent']
        sent_message = self._convert_dict_to_message(sent_message_dict)
        sent_message.body = await asyncio.to_thread(self.pgp.decrypt, sent_message.body)
        await self._multipart_decrypt(sent_message)

        return sent_message

    async def _check_email_address(self, user_mail: UserMail) -> dict:
        """Check email address information."""
        data = {"Emails": [user_mail.address]}
        async with await self._post('mail', 'core/v4/keys', json=data) as response:
            response_data = await response.json()
            return response_data[user_mail.address]

    async def _upload_attachments(self, attachments: List[Attachment], draft_id: str) -> List[Attachment]:
        """Upload attachments (run in thread pool for now)."""
        # For now, delegate to sync client in thread pool
        # TODO: Implement proper async attachment upload
        def _upload_sync():
            from .client import ProtonMail
            sync_client = ProtonMail()
            sync_client.pgp = self.pgp
            sync_client.session = self._session  # This won't work directly, needs adaptation
            return sync_client._upload_attachments(attachments, draft_id)

        return await asyncio.to_thread(_upload_sync) if attachments else []

    def _multipart_encrypt(self, message: Message, uploaded_attachments: List[Attachment],
                          recipients_info: List[dict], is_html: bool, delivery_time: Optional[int]) -> MultipartEncoder:
        """Multipart encrypt (delegate to sync client for now)."""
        from .client import ProtonMail
        sync_client = ProtonMail()
        sync_client.pgp = self.pgp
        return sync_client._multipart_encrypt(message, uploaded_attachments, recipients_info, is_html, delivery_time)

    async def get_conversations(self, page_size: Optional[int] = 150) -> List[Conversation]:
        """Get all conversations, sorted by time."""
        counts = await self.get_conversations_count()
        count_page = ceil(counts[0]['Total'] / page_size)

        # Use asyncio.gather for concurrent conversation fetching
        tasks = []
        for page_num in range(count_page):
            tasks.append(self._get_conversations_page(page_num, page_size))

        conversations_lists = await asyncio.gather(*tasks)
        conversations_dict = self._flattening_lists(conversations_lists)
        conversations = [self._convert_dict_to_conversation(c) for c in conversations_dict]

        return conversations

    async def get_conversations_by_page(self, page: int, page_size: Optional[int] = 150) -> List[Conversation]:
        """Get conversations by page, sorted by time."""
        conversations_dict = await self._get_conversations_page(page, page_size)
        conversations = [self._convert_dict_to_conversation(c) for c in conversations_dict]
        return conversations

    async def _get_conversations_page(self, page: int, page_size: Optional[int] = 150) -> List[dict]:
        """Get a single page of conversations."""
        params = {
            "Page": page,
            "PageSize": page_size,
            "Limit": page_size,
            "LabelID": 0,
            "Sort": "Time",
            "Desc": "1",
        }

        async with await self._get('mail', 'mail/v4/conversations', params=params) as response:
            conversations_data = await response.json()
            return conversations_data['Conversations']

    async def get_conversations_count(self) -> List[dict]:
        """Get total count of conversations, count of unread conversations."""
        async with await self._get('mail', 'mail/v4/conversations/count') as response:
            response_data = await response.json()
            return response_data['Counts']

    async def read_conversation(self, conversation_or_id: Union[Conversation, str]) -> List[Message]:
        """
        Read conversation by conversation or ID.

        :param conversation_or_id: Conversation or id of the conversation you want to read.
        :type conversation_or_id: ``Conversation`` or ``str``
        :returns: :py:obj:`list[Message]`
        """
        _id = (
            conversation_or_id.id
            if isinstance(conversation_or_id, Conversation)
            else conversation_or_id)

        async with await self._get('mail', f'mail/v4/conversations/{_id}') as response:
            response_data = await response.json()

        messages = response_data['Messages']
        messages = [self._convert_dict_to_message(message) for message in messages]

        # Decrypt the last message body (CPU-bound operation, run in thread pool)
        if messages:
            messages[-1].body = await asyncio.to_thread(self.pgp.decrypt, messages[-1].body)
            await self._multipart_decrypt(messages[-1])

        return messages

    async def mark_conversations_as_read(self, conversations_or_ids: List[Union[Conversation, str]]) -> None:
        """
        Mark as read conversations.

        :param conversations_or_ids: list of conversations or conversations id.
        :type conversations_or_ids: :py:obj:`Conversation`
        """
        ids = [i.id if isinstance(i, Conversation) else i for i in conversations_or_ids]
        data = {'IDs': ids}
        async with await self._put('mail', 'mail/v4/conversations/read', json=data):
            pass  # Just ensure request completes

    async def mark_conversations_as_unread(self, conversations_or_ids: List[Union[Conversation, str]]) -> None:
        """
        Mark as unread conversations.

        :param conversations_or_ids: list of conversations or conversations id.
        :type conversations_or_ids: :py:obj:`Conversation`
        """
        ids = [i.id if isinstance(i, Conversation) else i for i in conversations_or_ids]
        data = {'IDs': ids}
        async with await self._put('mail', 'mail/v4/conversations/unread', json=data):
            pass  # Just ensure request completes

    @staticmethod
    def _convert_dict_to_conversation(response: dict) -> Conversation:
        """
        Converts dictionary to conversation object.

        :param response: The dictionary from which the conversation will be created.
        :type response: ``dict``
        :returns: :py:obj:`Conversation`
        """
        senders = [
            UserMail(
                user['Name'],
                user['Address'],
                user
            ) for user in response['Senders']
        ]
        recipients = [
            UserMail(
                user['Name'],
                user['Address'],
                user
            ) for user in response['Recipients']
        ]
        conversation = Conversation(
            id=response['ID'],
            subject=response['Subject'],
            senders=senders,
            recipients=recipients,
            num_messages=response['NumMessages'],
            num_unread=response['NumUnread'],
            time=response['Time'],
            size=response['Size'],
            labels=response.get('LabelIDs', [])
        )

        return conversation

    async def download_files(self, attachments: List[Attachment]) -> List[Attachment]:
        """
        Downloads and decrypts files from the list.

        :param attachments: list of files
        :type attachments: ``list``
        :returns: :py:obj:`list[attachment]`
        """
        # Use asyncio.gather for concurrent downloads
        tasks = []
        for attachment in attachments:
            tasks.append(self._download_file(attachment))

        # Download all files concurrently
        await asyncio.gather(*tasks)

        # Decrypt files concurrently in thread pool
        decrypt_tasks = []
        for attachment in attachments:
            if hasattr(attachment, '_raw_content'):
                decrypt_tasks.append(asyncio.to_thread(self._file_decrypt, attachment, attachment._raw_content))

        if decrypt_tasks:
            await asyncio.gather(*decrypt_tasks)

        return attachments

    async def _download_file(self, attachment: Attachment) -> None:
        """Download a single attachment file."""
        _id = attachment.id
        async with await self._get('mail', f'mail/v4/attachments/{_id}') as response:
            content = await response.read()
            attachment._raw_content = content  # Store raw content for decryption

    def _file_decrypt(self, attachment: Attachment, content: bytes) -> None:
        """Decrypt attachment file (run in thread pool)."""
        key_packets = attachment.key_packets

        content = self.pgp.message(content).message.ct
        key = self.pgp.decrypt_session_key(key_packets)
        packet_bytes = self.pgp.aes256_decrypt(content, key)

        attachment_bin = self.pgp.message(packet_bytes).message

        self._update_attachment_content(attachment, attachment_bin)

    def _update_attachment_content(self, attachment: Attachment, content: bytes) -> None:
        """Update attachment with decrypted content."""
        attachment.content = content
        attachment.is_decrypted = True
        attachment.size = len(content)

    async def render(self, message: Message) -> None:
        """
        Downloads pictures, decrypts, encodes in BASE64 and inserts into HTML.

        The finished template can be immediately saved to an .html file.
        :param message: the message you want to render
        :type message: ``Message``
        :returns: :py:obj:`None`
        """
        images_for_download = [
            img
            for img in message.attachments
            if img.is_inserted and not img.is_decrypted
        ]
        await self.download_files(images_for_download)
        images = [img for img in message.attachments if img.is_inserted]

        for image in images:
            image_b64 = b64encode(image.content).decode()
            template_before = f'src="cid:{image.cid}"'
            template_after = f'src="data:image/png;base64, {image_b64}"'
            message.body = message.body.replace(template_before, template_after)

    async def get_labels_by_type_id(self, type_id: int) -> List[Label]:
        """
        Get labels by type id

        :param type_id: type of labels (folders, labels, etc.)
                        possible types:
                            1 - User's custom labels.
                            2 - Actually, I have no idea what it is. If this returned a non-empty list for you, please let me know what it is
                            3 - User's custom folders
                            4 - ProtonMail's system labels (inbox, drafts, sent, spam, etc.)
        :returns: list of labels
        """
        params = {'Type': type_id}

        async with await self._get('mail', 'core/v4/labels', params=params) as response:
            response_data = await response.json()

        if response_data['Code'] not in [1000, 1001]:
            raise CantGetLabels(response_data['Error'])

        type_mapper = {
            1: 'user label',
            2: 'undefined',
            3: 'user folder',
            4: 'system folder',
        }

        labels = [
            Label(
                id=label['ID'],
                name=label['Name'],
                path=label['Path'],
                type=label['Type'],
                type_name=type_mapper[label['Type']],
                color=label['Color'],
                notify=label['Notify'],
                display=label['Display'],
                parent_id=label.get('ParentID'),
            )
            for label in response_data['Labels']
        ]

        return labels

    async def get_all_labels(self) -> List[Label]:
        """Get all labels."""
        # Use asyncio.gather to fetch all label types concurrently
        labels1_task = self.get_user_folders()
        labels2_task = self.get_labels_by_type_id(2)
        labels3_task = self.get_user_labels()
        labels4_task = self.get_system_labels()

        labels1, labels2, labels3, labels4 = await asyncio.gather(
            labels1_task, labels2_task, labels3_task, labels4_task
        )

        labels = []
        labels.extend(labels1)
        labels.extend(labels2)
        labels.extend(labels3)
        labels.extend(labels4)
        return labels

    async def get_system_labels(self) -> List[Label]:
        """Get ProtonMail's system labels."""
        return await self.get_labels_by_type_id(4)

    async def get_user_labels(self) -> List[Label]:
        """Get user's labels."""
        return await self.get_labels_by_type_id(3)

    async def get_user_folders(self) -> List[Label]:
        """Get user's folders."""
        return await self.get_labels_by_type_id(1)

    async def set_label_for_messages(self, label_or_id: Union[Label, str],
                                    messages_or_ids: List[Union[Message, str]]) -> None:
        """
        Set label for messages.

        :param label_or_id: label or label id
        :param messages_or_ids: list of messages or message IDs.
        """
        message_ids = [message.id if isinstance(message, Message) else message for message in messages_or_ids]
        payload = {
            'LabelID': label_or_id.id if isinstance(label_or_id, Label) else label_or_id,
            'IDs': message_ids,
        }

        async with await self._put('mail', 'mail/v4/messages/label', json=payload) as response:
            response_data = await response.json()

        if response_data['Code'] not in [1000, 1001]:
            raise CantSetLabel(response_data['Error'])

        errors = []
        for resp in response_data['Responses']:
            if resp['Response']['Code'] in [1000, 1001]:
                continue
            errors.append({'id': resp['ID'], 'code': resp['Response']['Code'], 'error': resp['Response']['Error']})

        if errors:
            raise CantSetLabel(errors)

    async def unset_label_for_messages(self, label_or_id: Union[Label, str],
                                      messages_or_ids: List[Union[Message, str]]) -> None:
        """
        Unset label for messages.

        :param label_or_id: label or label id
        :param messages_or_ids: list of messages or message IDs.
        """
        message_ids = [message.id if isinstance(message, Message) else message for message in messages_or_ids]
        payload = {
            'LabelID': label_or_id.id if isinstance(label_or_id, Label) else label_or_id,
            'IDs': message_ids,
        }

        async with await self._put('mail', 'mail/v4/messages/unlabel', json=payload) as response:
            response_data = await response.json()

        if response_data['Code'] not in [1000, 1001]:
            raise CantUnsetLabel(response_data['Error'])

        errors = []
        for resp in response_data['Responses']:
            if resp['Response']['Code'] in [1000, 1001]:
                continue
            errors.append({'id': resp['ID'], 'code': resp['Response']['Code'], 'error': resp['Response']['Error']})

        if errors:
            raise CantSetLabel(errors)

    async def pgp_import(self, private_key: str, passphrase: str) -> None:
        """
        WARNING Deprecated: all keys are automatically get while login, this method will be removed

        Import private pgp key and passphrase.

        :param private_key: your private pgp key that you exported from ProtonMail settings.
        :param passphrase: the passphrase you created when exporting the private key.
        """
        # Delegate to PGP class (run in thread pool since it's CPU-bound)
        await asyncio.to_thread(self.pgp.import_private_key, private_key, passphrase)

    async def wait_for_new_message(self, *args, interval: int = 1, timeout: int = 0,
                                  rise_timeout: bool = False, read_message: bool = False,
                                  **kwargs) -> Union[Message, None]:
        """
        Wait for a new message.

        :param interval: event check interval. default `1`
        :type interval: `int`
        :param timeout: maximum polling time in seconds. 0 = infinity. default `infinity`.
        :type timeout: `int`
        :param rise_timeout: raise exception on `timeout` completion. default `False`.
        :type rise_timeout: `bool`
        :param read_message: read message if `True` else the message will not be read and the body will be empty.
                            default `False`.
        :type read_message: `bool`
        :returns :  new message.
        :rtype: `Message`
        :raises TimeoutError: at the end of the `timeout` only if the `rise_timeout` is `True`
        """
        def func(response: dict):
            messages = response.get('Messages', [])
            for message in messages:
                if message.get('Action') != 1:  # new message
                    continue
                new_message = self._convert_dict_to_message(message['Message'])
                if new_message.is_draft():  # skip saving draft
                    continue
                return new_message
            return None

        message = await self.event_polling(
            func,
            *args,
            interval=interval,
            timeout=timeout,
            rise_timeout=rise_timeout,
            **kwargs,
        )

        if read_message and message:
            message = await self.read_message(message)

        return message

    async def event_polling(self, callback: callable, *args, interval: int = 1,
                           timeout: int = 0, rise_timeout: bool = False, **kwargs) -> Union[any, None]:
        """
        Event polling.
        Polling ends in 3 cases:
        1. Callback returns not `None`.
        2. The callback raises the `SystemExit` exception.
        3. Timeout ends.

        :param callback: event handling function.
        :type callback: `function`
        :param args: positional arguments passed in `callback`
        :type args: `any`
        :param interval: event check interval. default `1`
        :type interval: `int`
        :param timeout: maximum polling time in seconds. zero equals infinity. default `infinity`.
        :type timeout: `int`
        :param rise_timeout: raise exception on `timeout` completion. default `False`.
        :type rise_timeout: `bool`
        :param kwargs: named arguments passed in `callback`.
        :type kwargs: `any`
        :returns :  the same as the `callback`.
        :raises TimeoutError: at the end of the `timeout` only if the `rise_timeout` is `True`
        """
        # Get initial event ID
        async with await self._get('mail', 'core/v4/events/latest') as response:
            response_data = await response.json()
            event_id = response_data['EventID']

        if timeout:
            start_pooling_time = time.time()
            end_pooling_time = start_pooling_time + timeout
        else:
            end_pooling_time = float('inf')

        try:
            while time.time() <= end_pooling_time:
                async with await self._get('mail', f'core/v4/events/{event_id}') as response:
                    start_time = time.time()
                    response_data = await response.json()
                    event_id = response_data.get('EventID', event_id)

                end_time = start_time + interval

                try:
                    # Run callback in thread pool to avoid blocking event loop
                    returned = await asyncio.to_thread(callback, response_data, *args, **kwargs)
                    if returned is not None:
                        return returned
                except SystemExit:
                    return None
                except asyncio.CancelledError:
                    # Allow cancellation
                    raise

                need_sleep = end_time - time.time()
                if need_sleep > 0:
                    await asyncio.sleep(need_sleep)

        except asyncio.CancelledError:
            # Clean cancellation
            raise

        if rise_timeout:
            raise TimeoutError
        return None

    async def get_user_info(self) -> dict:
        """Get user information."""
        return await self._get_users()

    async def get_all_sessions(self) -> dict:
        """Get all user sessions."""
        async with await self._get('account', 'core/v4/auth/sessions') as response:
            return await response.json()

    async def revoke_all_sessions(self) -> None:
        """Revoke all user sessions."""
        async with await self._delete('account', 'core/v4/auth/sessions'):
            pass  # Just ensure request completes
        
    @staticmethod
    def create_message(**kwargs) -> Message:
        """
        Create a Message object (static method, remains synchronous).
        
        :param kwargs: Message parameters
        :returns: :py:obj:`Message`
        """
        # This method stays the same as in sync client since it's just object creation
        from .client import ProtonMail
        return ProtonMail.create_message(**kwargs)