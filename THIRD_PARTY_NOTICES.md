# Third-Party Licenses & Attribution Notices

Sentinel AI integrates open-source Python packages, AI model weights, frontend libraries, icons, and fonts. This document records authoritative upstream licenses and redistribution obligations.

> **Sentinel AI License & Authorship:** `Copyright (C) 2026 Aryan Singh`. Sentinel AI is licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)** — see the verbatim [`LICENSE`](LICENSE) file in the repository root. This satisfies the copyleft requirements of `ultralytics` and `yolov8s.pt` (including historical commit `c5c3513`) with zero paid licenses or subscriptions.

---

## 1. Copyleft Notice — Ultralytics & YOLOv8s Weights

| Component | Upstream Project | License | Redistribution / Compliance Notes |
| --- | --- | --- | --- |
| `ultralytics` (`>=8.2.0,<9.0.0`) | [Ultralytics](https://github.com/ultralytics/ultralytics) | **GNU AGPL-3.0** (or commercial Ultralytics Enterprise License) | Strong copyleft. Public distribution or network deployment of a project incorporating Ultralytics code or weights requires compliance with GNU AGPL-3.0 (making the complete corresponding source code available under AGPL-3.0 and including the full AGPL-3.0 license text) or obtaining a commercial Ultralytics Enterprise License. |
| `yolov8s.pt` (model weights) | Ultralytics YOLOv8 (COCO pretrained) | **GNU AGPL-3.0** (per Ultralytics licensing terms) | Untracked from Git `HEAD` to avoid binary bloat; historical blob in baseline commit `c5c3513` and local user downloads are compliant with AGPL-3.0 under Sentinel AI's AGPL-3.0 `LICENSE` and attribution notices. Verify local downloads via `YOLO_MODEL_SHA256`. |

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

### IBM Plex Fonts (SIL Open Font License 1.1 — Verbatim Notice)

```text
Copyright 2019 IBM Corp. All rights reserved.
Reserved Font Name: "IBM Plex".

This Font Software is licensed under the SIL Open Font License, Version 1.1.
This license is copied below, and is also available with a FAQ at:
http://scripts.sil.org/OFL


-----------------------------------------------------------
SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
-----------------------------------------------------------

PREAMBLE
The goals of the Open Font License (OFL) are to stimulate worldwide
development of collaborative font projects, to support the font creation
efforts of academic and linguistic communities, and to provide a free and
open framework in which fonts may be shared and improved in partnership
with others.

The OFL allows the licensed fonts to be used, studied, modified and
redistributed freely as long as they are not sold by themselves. The
fonts, including any derivative works, can be bundled, embedded,
redistributed and/or sold with any software provided that any reserved
names are not used by derivative works. The fonts and derivatives,
however, cannot be released under any other type of license. The
requirement for fonts to remain under this license does not apply
to any document created using the fonts or their derivatives.

DEFINITIONS
"Font Software" refers to the set of files released by the Copyright
Holder(s) under this license and clearly marked as such. This may
include source files, build scripts and documentation.

"Reserved Font Name" refers to any names specified as such after the
copyright statement(s).

"Original Version" refers to the collection of Font Software components as
distributed by the Copyright Holder(s).

"Modified Version" refers to any derivative made by adding to, deleting,
or substituting -- in part or in whole -- any of the components of the
Original Version, by changing formats or by porting the Font Software to a
new environment.

"Author" refers to any designer, engineer, programmer, technical
writer or other person who contributed to the Font Software.

PERMISSION & CONDITIONS
Permission is hereby granted, free of charge, to any person obtaining
a copy of the Font Software, to use, study, copy, merge, embed, modify,
redistribute, and sell modified and unmodified copies of the Font
Software, subject to the following conditions:

1) Neither the Font Software nor any of its individual components,
in Original or Modified Versions, may be sold by itself.

2) Original or Modified Versions of the Font Software may be bundled,
redistributed and/or sold with any software, provided that each copy
contains the above copyright notice and this license. These can be
included either as stand-alone text files, human-readable headers or
in the appropriate machine-readable metadata fields within text or
binary files as long as those fields can be easily viewed by the user.

3) No Modified Version of the Font Software may use the Reserved Font
Name(s) unless explicit written permission is granted by the corresponding
Copyright Holder. This restriction only applies to the primary font name as
presented to the users.

4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
Software shall not be used to promote, endorse or advertise any
Modified Version, except to acknowledge the contribution(s) of the
Copyright Holder(s) and the Author(s) or with their explicit written
permission.

5) The Font Software, modified or unmodified, in part or in whole,
must be distributed entirely under this license, and must not be
distributed under any other license. The requirement for fonts to
remain under this license does not apply to any document created
using the Font Software.

TERMINATION
This license becomes null and void if any of the above conditions are
not met.

DISCLAIMER
THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
INCLUDING ANY GENERAL, SPECIAL, INDIRECT, OR CONSEQUENTIAL DAMAGES OR
ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS,
WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION,
ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS
FONT SOFTWARE.
```

