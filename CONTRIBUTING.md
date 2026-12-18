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

## Releasing

Releases are what systemd servers update from (`whisper-server-update`), so publish one after a change to the server files or a new tested whisper.cpp release. Versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html); the project stays below 1.0.0 until every platform is tested.

1. In a pull request:
   - [CHANGELOG.md](CHANGELOG.md): rename the entries under Unreleased to `## [X.Y.Z] - YYYY-MM-DD`, leave an empty `## [Unreleased]` above it, and update the links at the bottom (`[Unreleased]` compares `vX.Y.Z...HEAD`, `[X.Y.Z]` points at the release).
   - `CITATION.cff`: `version: "X.Y.Z"` and `date-released` with the same date.
   - `codemeta.json`: `"version": "X.Y.Z"`.
2. Once it is merged, tag that merge commit and push the tag. The second command finds the commit that first set the version. Name it in the tag command, so nothing merged later gets into the release:

   ```bash
   git fetch origin
   git log --reverse --oneline --first-parent -S'version: "X.Y.Z"' origin/main -- CITATION.cff | head -n 1     # the merge commit
   git tag -a vX.Y.Z -m "whispercpp-extras vX.Y.Z" <merge commit> && git push origin vX.Y.Z
   ```

3. The release workflow checks that the tag is on `main`, that the three files name its version and that no newer version is published, then publishes the release with its CHANGELOG section as notes, the repo as `whispercpp-extras-X.Y.Z.tar.gz`, and `SHA256SUMS`. If a check fails, nothing is published: delete the tag (`git push origin :vX.Y.Z` and `git tag -d vX.Y.Z`), fix what the check names and tag again. If the fix was a new pull request, tag its merge commit. If publishing itself fails, re-run the workflow: it removes the draft the failed run left and publishes again.

With **Release immutability** turned on in the repository settings, a published release's files and tag cannot change afterwards; a fix then needs a new version.
