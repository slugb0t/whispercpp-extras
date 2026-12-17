# Contributing

Thanks for helping improve whispercpp-extras. Bug reports, documentation fixes, tests, and platform fixes are welcome. Please follow the [code of conduct](CODE_OF_CONDUCT.md).

This repository adds clients and server setup tools around an unchanged whisper.cpp release. Changes to the speech recognition engine belong [upstream](https://github.com/ggml-org/whisper.cpp).

## Before opening an issue

- Check the [README troubleshooting section](README.md#troubleshooting) and existing issues.
- Use the bug report, feature request, or usage question form. Include your operating system and the component involved.
- Use synthetic text and audio when demonstrating a problem. Remove API keys, private server addresses, personal transcripts, and identifying information from logs and screenshots.
- Report vulnerabilities privately using [SECURITY.md](SECURITY.md).

## Development setup

See the README for [installation](README.md#install) and [development and test commands](README.md#development).

## Pull requests

- Keep the change focused and explain the problem and resulting behavior.
- Include regression tests when behavior changes. Documentation-only changes should have their links and commands checked.
- Add a line to [CHANGELOG.md](CHANGELOG.md) under Unreleased for any change users will notice.
- Say what you tested, on which platform, and what remains untested. Do not claim a manual desktop check from a mocked unit test.
- Keep dependencies justified, and preserve the privacy boundaries documented in [docs/security.md](docs/security.md).
- Use the existing Python and shell style, UTF-8, and LF line endings. Avoid unrelated formatting changes.
- Do not commit local configuration, recordings, credentials, logs, model weights, or third-party binaries.

Please use a change-type prefix such as `feat:`, `fix:`, or `docs:` and a matching [Gitmoji](https://gitmoji.dev/) in pull request titles and commit messages. Choose your own clear description of the change, for example `fix: :bug: Handle an unavailable microphone`.

By contributing, you agree that your contributions are distributed under this repository's [MIT license](LICENSE).

## Citation and project metadata

Keep `CITATION.cff`, `codemeta.json`, and the repository description consistent when the project's name or scope changes. The project metadata workflow validates citation metadata, JSON syntax, and issue form YAML when those files change.
