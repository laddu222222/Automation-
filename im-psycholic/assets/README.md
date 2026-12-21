# Licensed media library

The system only uses audio assets that carry a **license record**. Unlicensed
files in these folders are ignored by the pipeline (the license gate blocks
publishing if an asset without a license record is referenced).

## BGM (`assets/bgm/`)

1. Place royalty-free / commercially licensed music tracks here, e.g.
   `assets/bgm/studio-tension.mp3`.
2. Create (or extend) `assets/bgm/licenses.json`:

```json
[
  {
    "file": "studio-tension.mp3",
    "name": "Studio Tension",
    "license": "CC0-1.0 via freemusicarchive.org",
    "source": "https://...",
    "notes": "purchased/royalty-free - cleared for YouTube monetization"
  }
]
```

The BGM + Sound SFX Master agent picks from **only** the entries in this file.
If the file or library is empty, videos are published dialogue-only — no
unlicensed music is ever added.

## SFX (`assets/sfx/`)

Same pattern: `assets/sfx/*.mp3` + `assets/sfx/licenses.json`.

## Fonts / images

Original generated visuals are preferred. If you add any external font or
image asset, record it the same way so the copyright gate can verify it.

## Voice

Voices come from your ElevenLabs account (pinned voice IDs in `.env`).
Voice cloning is only permitted with documented consent (Agent 17 refuses
otherwise).
