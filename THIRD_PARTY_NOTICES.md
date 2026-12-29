# Third-Party Licenses & Attribution Notices

Sentinel AI integrates open-source Python packages, AI model weights, frontend libraries, icons, and fonts. This document records authoritative upstream licenses and redistribution obligations.

> **Project License Status:** No top-level `LICENSE` file has been assigned to Sentinel AI's original source code yet pending explicit maintainer license selection (see [Copyleft Notice](#1-copyleft-notice--ultralytics--yolov8s-weights) below).

---

## 1. Copyleft Notice — Ultralytics & YOLOv8s Weights

| Component | Upstream Project | License | Redistribution / Compliance Notes |
| --- | --- | --- | --- |
| `ultralytics` (`>=8.2.0,<9.0.0`) | [Ultralytics](https://github.com/ultralytics/ultralytics) | **GNU AGPL-3.0** (or commercial Ultralytics Enterprise License) | Strong copyleft. Public distribution or network deployment of a project incorporating Ultralytics code or weights requires compliance with GNU AGPL-3.0 (making the complete corresponding source code available under AGPL-3.0 and including the full AGPL-3.0 license text) or obtaining a commercial Ultralytics Enterprise License. |
| `yolov8s.pt` (model weights) | Ultralytics YOLOv8 (COCO pretrained) | **GNU AGPL-3.0** (per Ultralytics licensing terms) | Untracked from Git `HEAD` to avoid binary bloat and direct weight redistribution; acquired locally by the user and optionally verified via `YOLO_MODEL_SHA256`. |

---

## 2. Python Runtime Dependencies

Verified against installed package metadata (`importlib.metadata`):

| Package | License | Notes |
| --- | --- | --- |
| `Flask` | BSD-3-Clause | Pallets Projects |
| `Flask-Cors` | MIT | Cory Dolphin |
| `python-dotenv` | BSD-3-Clause | Saurabh Kumar |
| `Pillow` | MIT-CMU (HPND) | Secret Labs AB / Pillow Contributors |
| `cryptography` | Apache-2.0 OR BSD-3-Clause | PyCA |
| `waitress` | ZPL-2.1 (Zope Public License) | Pylons Project |
| `psutil` | BSD-3-Clause | Giampaolo Rodola |
| `NumPy` | BSD-3-Clause | NumPy Developers |
| `opencv-python` | Apache-2.0 | OpenCV / Skvark |
| `PyTorch` (`torch`) | BSD-3-Clause / Apache-2.0 (LLVM exception) | PyTorch Contributors |
| `torchvision` | BSD-3-Clause | PyTorch Contributors |

---

## 3. Frontend Libraries, Icons & Fonts

Verified against `frontend/package-lock.json`:

| Package | License | Attribution / Notice Requirements |
| --- | --- | --- |
| `react`, `react-dom` | MIT | Meta Platforms, Inc. and affiliates |
| `react-router-dom` | MIT | Remix Software Inc. / Shopify Inc. |
| `vite`, `@vitejs/plugin-react` | MIT | Evan You and Vite Contributors |
| `typescript` | Apache-2.0 | Microsoft Corporation |
| `lucide-react` | **ISC** | Lucide Contributors (see ISC notice below) |
| `@fontsource/ibm-plex-sans`, `@fontsource/ibm-plex-mono` | **SIL Open Font License 1.1 (OFL-1.1)** | IBM Corp. — Reserved Font Name: `IBM Plex` (see SIL OFL notice below) |
| `axe-core` *(devDependency only)* | MPL-2.0 | Deque Systems, Inc. (test runner only; not bundled in `frontend/dist`) |
| `vitest`, `@testing-library/*`, `eslint`, `jsdom` *(devDependencies)* | MIT | Test and lint tooling only; not bundled in `frontend/dist` |

---

## 4. Required Upstream Permission Notices

### Lucide Icons (ISC License)

```text
ISC License

Copyright (c) for portions of Lucide are held by Cole Bemis 2013-2022 as part of
Feather (MIT). All other copyright (c) for Lucide are held by Lucide Contributors 2022.

Permission to use, copy, modify, and/or distribute this software for any purpose
with or without fee is hereby granted, provided that the above copyright notice
and this permission notice appear in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND THE AUTHOR DISCLAIMS ALL WARRANTIES WITH
REGARD TO THIS SOFTWARE INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND
FITNESS. IN NO EVENT SHALL THE AUTHOR BE LIABLE FOR ANY SPECIAL, DIRECT,
INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS
OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER
TORTIOUS ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF
THIS SOFTWARE.
```

### IBM Plex Fonts (SIL Open Font License 1.1 Summary & Notice)

```text
Copyright © 2017 IBM Corp. with Reserved Font Name "IBM Plex".

These fonts are licensed under the SIL Open Font License, Version 1.1
(https://openfontlicense.org/open-font-license-official-text/).
- The fonts may be used, studied, modified, and redistributed freely when
  bundled with software, provided the copyright notice and SIL OFL 1.1 license
  text are retained and the font files are not sold by themselves.
- Modified versions of the font files must not use the Reserved Font Name
  "IBM Plex" without explicit written permission from IBM Corp.
```

