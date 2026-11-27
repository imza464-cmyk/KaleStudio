# Security Policy

## Privacy & Zero-Telemetry Guarantee
- **KaleStudio** makes **zero** background telemetry, analytics, or IP-reporting requests.
- Local embedded WebSocket hub binds strictly to `localhost` by default.
- Serverless **KaleNet** mode uses ephemeral unlinkable BIP-340 Schnorr session keypairs and authenticated `HMAC-SHA256` room envelopes (`kn1:` / `KNB1`).
- Stream keys configured for RTMP Simulcast (Twitch, YouTube, Kick) are stored strictly in `~/.kalestudio/studio_profile.json` on the user's machine and are excluded via `.gitignore`.

## Reporting a Vulnerability
Please open a private GitHub Security Advisory on this repository rather than posting exploit details in a public issue. Include reproduction steps and affected OS/Python versions.
