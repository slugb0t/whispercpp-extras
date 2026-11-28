# Security

## Reporting a problem

Please report security problems privately to [wheresdorian@gmail.com](mailto:wheresdorian@gmail.com), with `whispercpp-extras security` in the subject. Do not open a public issue for them.

If GitHub private vulnerability reporting is available, you can instead use [Report a vulnerability](https://github.com/slugb0t/whispercpp-extras/security/advisories/new). This feature needs to be enabled on a public repository; the email contact works independently of it.

Useful to include: what you found, how to reproduce it, which part (dictation app, `transcribe`, server scripts, Docker setup) and which system. Use synthetic audio and redact credentials and personal transcripts. I aim to acknowledge reports within a week; this is a best-effort project rather than a guaranteed response service.

## What is covered

The code in this repository, on its latest commit. Problems in whisper.cpp itself belong to [whisper.cpp](https://github.com/ggml-org/whisper.cpp/security).

## How this project handles security

What leaves your computer, what is stored, and how to run the server safely: [docs/security.md](docs/security.md).
