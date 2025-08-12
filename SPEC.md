# Specification for Async ProtonMail Client

## Overview
Create an `AsyncProtonMail` client that mirrors the functionality of the existing synchronous `ProtonMail` client but designed for asynchronous operations. The client should handle multiple concurrent requests efficiently while maintaining the same API surface and behavior as the synchronous version.

## Requirements

### 1. API Compatibility
The async client must provide async versions of all public methods from the synchronous client:

**Core Authentication & Session Management:**
- `async def login(username, password, getter_2fa_code=None, login_type=LoginType.WEB, captcha_config=CaptchaConfig())`
- `async def load_session(path, auto_save=True)`  
- `async def save_session(path)`
- `async def get_user_info()` 
- `async def get_all_sessions()`
- `async def revoke_all_sessions()`

**Message Operations:**
- `async def get_messages(page_size=150, label_or_id='5') -> list[Message]`
- `async def get_messages_by_page(page, page_size=150) -> list[Message]`  
- `async def get_messages_count() -> list[dict]`
- `async def read_message(message_or_id) -> Message`
- `async def send_message(message, is_html=True, delivery_time=None, account_address=None) -> Message`
- `async def create_draft(message, decrypt_body=True, account_address=None) -> Message`
- `async def delete_messages(messages_or_ids)`
- `async def mark_messages_as_read(messages_or_ids)`
- `async def mark_messages_as_unread(messages_or_ids)`

**Conversation Operations:**
- `async def get_conversations(page_size=150) -> list[Conversation]`
- `async def get_conversations_count() -> list[dict]`
- `async def read_conversation(conversation_or_id) -> list[Message]`
- `async def mark_conversations_as_read(conversations_or_ids)`
- `async def mark_conversations_as_unread(conversations_or_ids)`

**Attachment Operations:**
- `async def download_files(attachments) -> list[Attachment]`
- `async def render(message)`

**Label Operations:**
- `async def get_all_labels() -> list[Label]`
- `async def get_system_labels() -> list[Label]`
- `async def get_user_labels() -> list[Label]` 
- `async def get_user_folders() -> list[Label]`
- `async def get_labels_by_type_id(type_id) -> list[Label]`
- `async def set_label_for_messages(label_or_id, messages_or_ids)`
- `async def unset_label_for_messages(label_or_id, messages_or_ids)`

**Event System:**
- `async def wait_for_new_message(interval=1, timeout=0, rise_timeout=False, read_message=False) -> Message | None`
- `async def event_polling(callback, *args, interval=1, timeout=0, rise_timeout=False, **kwargs)`

**Utility Methods:**
- `async def pgp_import(private_key, passphrase)`
- `create_message(**kwargs) -> Message` (static method, stays synchronous)

### 2. Architecture & Design

**Base Structure:**
```python
class AsyncProtonMail:
    def __init__(self, proxy=None, logging_level=2, logging_func=print):
        # Same initialization as sync client but with aiohttp.ClientSession
        self.session = aiohttp.ClientSession()  # Replace requests.Session
        # Keep all other attributes: logger, pgp, user, account_addresses, etc.
```

**Session Management:**
- Use `aiohttp.ClientSession` instead of `requests.Session` for all HTTP operations
- Maintain same proxy, headers, and authentication token handling
- Support async context manager usage: `async with AsyncProtonMail() as client:`
- Session persistence should work identically to sync version

**Error Handling:**
- Keep all existing custom exceptions from `exceptions.py`
- Handle `aiohttp` specific errors and translate to existing exception types
- Maintain same retry logic for token refresh

### 3. Implementation Details

**HTTP Operations:**
- Replace all `requests` calls with `aiohttp` equivalents
- Convert `_get`, `_post`, `_put`, `_delete` methods to async
- Maintain same request/response processing logic
- Keep all existing headers, authentication, and proxy handling

**Concurrency:**
- Use `asyncio.gather()` for operations that can be parallelized
- Replace existing `_async_helper()` with native async/await patterns
- Support concurrent message fetching, attachment downloads, etc.

**Event Polling:**
- `event_polling()` should use `asyncio.sleep()` instead of `time.sleep()`
- Support cancellation via `asyncio.CancelledError`
- Allow multiple concurrent polling operations

**PGP Operations:**
- Keep PGP operations synchronous (they're CPU-bound, not I/O-bound)
- Run CPU-intensive PGP operations in thread pool if needed: `await asyncio.to_thread()`

### 4. Dependencies

**New Requirements:**
- Keep all existing dependencies from `requirements.txt`
- Already includes `aiohttp` - ensure version compatibility
- May need `aiofiles` for async file operations (session loading/saving)

**Compatibility:**
- Must work with Python 3.9+ (same as sync client)
- Should coexist with sync client in same codebase

### 5. File Structure

**Implementation Location:**
- Create new file: `src/protonmail/async_client.py`
- Or extend existing: add `AsyncProtonMail` class to `client.py`
- Update `__init__.py` to export `AsyncProtonMail`

**Code Organization:**
- Mirror the method organization from sync client
- Keep same private method structure (`_async_get`, `_async_post`, etc.)
- Reuse data models, constants, exceptions, and utilities

### 6. Performance Characteristics

**Expected Improvements:**
- Multiple message fetching: 5-10x faster with concurrent requests
- Attachment downloads: Significant speedup with parallel downloads  
- Event polling: Non-blocking, allows multiple concurrent watchers
- Session operations: Better resource utilization

**Memory Usage:**
- Similar memory footprint to sync client
- Connection pooling via aiohttp should reduce resource usage

### 7. Testing Strategy

**Compatibility Testing:**
- All existing sync client functionality must work identically in async version
- Same authentication flows, message handling, encryption/decryption
- Session persistence must be cross-compatible

**Performance Testing:**
- Benchmark concurrent operations vs sequential sync operations
- Test event polling under load
- Verify no resource leaks with long-running operations

**Error Testing:**
- Network failures, timeout handling
- Token expiration and refresh
- CAPTCHA handling in async context

### 8. Migration & Usage

**Backward Compatibility:**
- Sync client remains unchanged and fully supported
- No breaking changes to existing APIs or data models

**Usage Patterns:**
```python
# Basic usage
async with AsyncProtonMail() as client:
    await client.login(username, password)
    messages = await client.get_messages()
    
# Event monitoring
async def message_handler(event_data):
    # Handle new message
    pass

await client.event_polling(message_handler, interval=1)

# Concurrent operations
messages, labels, attachments = await asyncio.gather(
    client.get_messages(),
    client.get_all_labels(),
    client.download_files(some_attachments)
)
```

**Resource Management:**
- Client should support both context manager and manual session management
- Clear documentation on proper async resource cleanup

### 9. Implementation Priority

**Phase 1 - Core Infrastructure:**
1. Basic AsyncProtonMail class with aiohttp session management
2. Async HTTP methods (_async_get, _async_post, etc.)
3. Authentication flow (login, session handling)

**Phase 2 - Message Operations:**  
1. Message fetching (get_messages, read_message)
2. Message sending (send_message, create_draft)
3. Basic CRUD operations (delete, mark as read/unread)

**Phase 3 - Advanced Features:**
1. Event polling system
2. Concurrent attachment operations
3. Label management
4. Full feature parity with sync client

### 10. Success Criteria

**Functional Requirements:**
- [ ] All public sync methods have async equivalents
- [ ] Authentication and session management work identically  
- [ ] PGP encryption/decryption functionality preserved
- [ ] Event polling supports multiple concurrent watchers
- [ ] CAPTCHA handling works in async context

**Performance Requirements:**
- [ ] Concurrent message fetching is 3+ times faster than sequential
- [ ] Memory usage within 20% of sync client
- [ ] Event polling introduces < 1% CPU overhead when idle

**Quality Requirements:**
- [ ] No resource leaks during long-running operations
- [ ] Proper error handling and exception translation
- [ ] Session persistence maintains compatibility with sync client
- [ ] Code follows existing project patterns and conventions
