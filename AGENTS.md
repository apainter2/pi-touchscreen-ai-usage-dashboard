# Working on this project

Read [Contributing](CONTRIBUTING.md) and the [security policy](SECURITY.md).
Preserve unrelated work. Keep examples fictional and generate test credentials
at runtime. Never include private settings, personal paths or logs in changes.

Run these checks from the project root with Python 3.13 or later and OpenSSL installed.

```sh
python3 -m unittest discover -s tests
python3 scripts/check_privacy.py
git diff --check
```

Update the relevant guides with each behaviour change. Describe the tests run
and any hardware or deployment checks still needed.
