# Contributing to Google Home Task Relay

Thanks for your interest in contributing! Here's how you can help.

## Reporting Issues

- Check [existing issues](https://github.com/sseanik/google-home-task-relay/issues) first
- Include your Pi model, OS version, and Python version
- Include relevant log output (`sudo journalctl -u task-relay -n 50`)

## Pull Requests

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/my-feature`)
3. Make your changes
4. Test on a Raspberry Pi if possible
5. Submit a pull request

## Development Setup

```bash
git clone https://github.com/sseanik/google-home-task-relay.git
cd google-home-task-relay/pi
python3 -m venv venv
source venv/bin/activate
pip install flask waitress google-cloud-texttospeech pychromecast google-api-python-client google-auth google-auth-oauthlib requests Pillow
```

## Guidelines

- Keep changes focused and minimal
- Test with both Google Tasks and Todoist if touching task provider code
- Don't commit credentials or personal configuration
- Follow existing code style

## Architecture

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for a technical overview of the system.
