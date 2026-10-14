# Contributing

Thanks for your interest in Jarvis. Issues and pull requests are welcome.

## Getting set up

Follow the install steps in the [README](README.md): `make setup`, then `make run`. Read [docs/architecture.md](docs/architecture.md) for how the app, the brain and the model fit together.

## Making changes

- **Brain (Python):** code lives in `brain/jarvis`. Run `make test` before sending a change, and add unit tests for new behaviour. Tests use fake clients and never call a real model.
- **App (Swift):** code lives in `app/Sources/Jarvis`. `make app` rebuilds and re-signs `~/Applications/Jarvis.app`; `make restart` relaunches it.
- **New tools** go through the same pipeline as every other tool: implement `prepare()` with an honest risk assessment and `run()`. If a tool can change data or reach outside the Mac, it must ask for approval.
- **New providers** are a few lines in `brain/jarvis/providers.py` when they speak the OpenAI API.
- **Style:** match the surrounding code. The codebase keeps comments to a minimum; prefer clear names.

## Pull requests

- Keep each pull request focused on one change and describe how you tested it.
- Changes to the safety policy (`policy.py`, approval flow, untrusted-content handling) need tests that show the new behaviour.
- Don't include personal data, screenshots of your screen, or API keys in commits.

## Reporting security issues

Please follow [SECURITY.md](SECURITY.md) and report privately.
