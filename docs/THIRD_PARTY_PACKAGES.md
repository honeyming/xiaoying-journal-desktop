# Third-party packages and notices

The project code is MIT licensed. The standalone Windows build bundles Python
and the following runtime dependencies; each retains its own license.

| Component | License |
| --- | --- |
| Python, Tcl/Tk | Python Software Foundation License / Tcl/Tk license |
| FastAPI | MIT |
| Uvicorn | BSD-3-Clause |
| python-multipart | Apache-2.0 |
| HTTPX | BSD-3-Clause |
| Pillow | MIT-CMU |
| cryptography | Apache-2.0 OR BSD-3-Clause |
| websockets | BSD-3-Clause |
| pytest | MIT |
| pytest-asyncio | Apache-2.0 |

`PyInstaller` is used only as a build tool and is not a runtime API dependency.
Its GPLv2-or-later license includes the standard exception permitting built
applications to be distributed under another license.

The tray is implemented directly with Windows `ctypes`/Win32 APIs from the
Python standard library. Pending legal review, this repository deliberately
does not depend on `pystray` or other LGPL GUI libraries in the bundled exe.

Before a public binary release, generate and archive the exact license texts
from the release build environment, and review transitive dependency metadata.
