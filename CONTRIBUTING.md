# Contributing to Nova

Thanks for helping out. Bug reports, ideas and pull requests are all welcome.

## Reporting bugs and ideas

Use the issue templates under **Issues → New issue**. For bugs, attach `logs\overlay.log` (remove anything private first) and say which Windows version and backend you use.

## Development setup

Nova targets Windows. You need Python 3.11 or 3.12.

```bat
git clone https://github.com/dbd1911/nova.git
cd nova
setup.bat
run-debug.bat
```

`run-debug.bat` keeps a console open so you can see errors.

## Running the tests

```bat
.venv\Scripts\python -m pip install pytest pyflakes
.venv\Scripts\python -m pyflakes overlay_app
.venv\Scripts\python -m pytest -q tests
```

The tests run headless and offline. Mouse, keyboard, screen capture, the speaker and the model API are replaced with fakes, and speech detection runs on small recorded clips in `tests/fixtures`. GitHub Actions runs the same checks on every push and pull request.

## Pull requests

- Keep each pull request to one change, and add or update a test for it.
- Run the lint and tests above before opening it.
- Add a line to the "Unreleased" section of `CHANGELOG.md`.
- Anything that changes what Nova can do on someone's computer (new actions, looser safety instructions) needs a clear explanation of why it's safe.

## Where things live

See [How it works](README.md#how-it-works) in the README.
