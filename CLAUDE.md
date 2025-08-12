# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is an unofficial Python API client for ProtonMail that enables programmatic access to ProtonMail accounts. The client supports reading, sending, and deleting messages, as well as rendering templates with embedded images.

**Key Features:**
- Full ProtonMail API integration
- PGP encryption/decryption handling
- Attachment management with automatic encryption
- CAPTCHA solving (both automatic and manual)
- Session management and persistence
- Event polling for real-time message monitoring
- Multi-recipient support (internal ProtonMail and external email providers)

## Architecture

### Core Components

- **`client.py`** (1577 lines) - Main API client with all ProtonMail operations
- **`models.py`** (247 lines) - Data classes for Message, Attachment, UserMail, etc.
- **`pgp.py`** (178 lines) - PGP encryption/decryption operations
- **`utils/pysrp.py`** (172 lines) - SRP (Secure Remote Password) protocol implementation
- **`constants.py`** (37 lines) - API endpoints, headers, and version constants
- **`exceptions.py`** (47 lines) - Custom exception classes
- **`logger.py`** (46 lines) - Logging utilities with color support

### Key Data Models

- **Message** - Core email message with sender, recipients, attachments, PGP handling
- **Attachment** - File attachments with encryption/decryption support
- **UserMail** - Email address representation with name parsing
- **AccountAddress** - ProtonMail account addresses (users can have multiple)
- **Conversation** - Message thread representation
- **Label** - ProtonMail folder/label system

### Authentication Flow

1. **Login Types**: WEB (more secure, web-like) vs DEV (simpler, more CAPTCHA prone)
2. **SRP Protocol**: Secure Remote Password authentication
3. **PGP Key Management**: Automatic key retrieval and management
4. **Session Persistence**: Save/load sessions to avoid repeated authentication

## Development Commands

### Package Management
```bash
# Install dependencies
pip install -r requirements.txt

# Install development dependencies  
pip install -r requirements-dev.txt

# Build package
python -m build

# Upload to PyPI
twine upload dist/*
```

### Python Environment
- **Python Version**: 3.9+ (specified in pyproject.toml)
- **Package Structure**: Standard setuptools with dynamic dependencies
- **Main Dependencies**: PGPy13, aiohttp, requests, cryptography, opencv-python, numpy

### Testing and Quality
No formal test suite is present. Testing appears to be done manually or through examples in the README.

## Common Development Patterns

### Message Operations
```python
# Reading messages
message = proton.read_message(message_id)
messages = proton.get_messages(page_size=150)

# Creating and sending
new_message = proton.create_message(recipients=["user@example.com"], subject="Test", body="Hello")
sent = proton.send_message(new_message)
```

### Attachment Handling
```python
# Create attachment
attachment = proton.create_attachment(content=file_bytes, name="file.pdf")

# Download and decrypt
proton.download_files([attachment])
```

### Event Polling
```python
# Wait for new messages
new_message = proton.wait_for_new_message(interval=1, timeout=60)

# Custom event handling
proton.event_polling(callback_function, interval=1)
```

## Security Considerations

- **PGP Encryption**: All message content is automatically encrypted/decrypted
- **Session Security**: Session files contain sensitive authentication data
- **CAPTCHA Handling**: Supports both automatic (CV2-based) and manual solving
- **Token Management**: Automatic refresh of access tokens (24-hour expiry)

## API Integration Details

### ProtonMail Endpoints
- **Account API**: `https://account.proton.me/api` - Authentication, user management
- **Mail API**: `https://mail.proton.me/api` - Message operations, attachments
- **Core API**: `https://api.protonmail.ch/api` - Address management, labels

### Request Patterns
- All requests use custom headers mimicking web client behavior
- Proxy support for all HTTP operations
- Automatic retry logic for expired tokens
- Session-based authentication with refresh capability

## Implementation Notes

- **Async Operations**: Uses aiohttp for concurrent message/attachment operations
- **Multipart Encryption**: Complex message encryption for external vs internal recipients
- **CAPTCHA Auto-solving**: Computer vision approach using OpenCV and NumPy
- **Session Persistence**: Pickle-based session storage with automatic token refresh
- **Error Handling**: Comprehensive custom exceptions for different failure scenarios

## Development Tips

- The main `ProtonMail` class is the primary interface - all operations go through it
- Message body content is automatically encrypted/decrypted transparently
- External recipients receive different message formats than internal ProtonMail users
- Session files should be kept secure as they contain full account access
- CAPTCHA solving may require multiple attempts - implement retry logic when needed