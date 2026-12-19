# Security policy

Nova controls a real computer: it clicks, types and reads the screen on its own. Security problems in it can matter a lot, so please report them privately.

## Reporting a vulnerability

Please **don't open a public issue**. Instead, use GitHub's private reporting: go to the repository's **Security** tab and click **Report a vulnerability**. Include:

- what an attacker could make Nova do, and under what conditions
- steps to reproduce, or a proof of concept
- your Windows version, Nova version (shown in the Settings window title) and backend (Claude or Ollama)

You'll get an acknowledgement as soon as possible. Fixes are released as a new version and noted in the [changelog](CHANGELOG.md).

## In scope

- Ways for content on screen (web pages, emails, documents) to make Nova take actions the user didn't ask for (prompt injection), beyond what the [Safety](README.md#safety) section already describes
- Leaking the API key, screenshots or transcripts anywhere other than the model the user chose
- Bypassing the stop/kill switch
- Problems in setup scripts or dependencies that put users at risk

## Supported versions

Only the latest release gets security fixes.
