# Attribution, Prior Art, and Originality Notice

This repository contains **original, clean-room Python standard library implementations** released under the MIT License (`LICENSE`). No third-party source code or copyrighted media is copied or vendored.

| Concept Used | Foundational Reference / Standard | Our Implementation |
| :--- | :--- | :--- |
| Loudness Normalization (`LUFS` / True Peak) | ITU-R BS.1770; EBU R128 loudness standards | Target/ceiling parameters declared in `config/remix_grid.json` and passed to user-installed FFmpeg. |
| Audio Onset Detection (Spectral/Energy Flux) | J. P. Bello et al. (2005), *IEEE TSAP* tutorial on onset detection | Adaptive energy-flux onset peaking inside `beat_sync.py`. |
| External Media Engine Invocation | FFmpeg project (user-installed binary; not bundled) | Subprocess command-plan builders with strict rights checks and path escaping. |
| Rights-First Attribution Discipline | Creative Commons / standard licensing notice practices | Fail-closed `rights_gate.py` rejecting missing rights, missing attribution, expired terms, or DRM sources. |

Please report any missing attribution or license notice issue via the repository tracker.
