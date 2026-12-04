Nukomfy v0.1.1
==============

Nukomfy is a Python plugin for Foundry Nuke that lets you turn ComfyUI workflows into reusable Nuke gizmos, send jobs to ComfyUI machines on your network, monitor progress in real time, and import the generated frames straight back into your comp.

TDs set up each gizmo once. Artists tweak only the essential knobs, directly in their comp. No context-switching, no external node graphs to manage.


Demo
----

Watch the demo on YouTube: https://www.youtube.com/watch?v=8bWeZeOOndw


Requirements
------------

- Nuke 14.1 or later.
- ComfyUI reachable over HTTP (latest stable recommended).
- ComfyUI-Nukomfy-Suite (https://github.com/francescolorussi/ComfyUI-Nukomfy-Suite) installed on every ComfyUI instance. It provides the NukomfyRead and NukomfyWrite nodes that move frames between Nuke and ComfyUI, and unlocks admin features like reboot, machine availability control, and artists' queue management.
- Shared folders: the folders used across machines must be reachable from all of them. If your machines run different operating systems and each reaches those folders through a different path, Nuke's path substitution rules can translate between them.
- websocket-client (optional): enables real-time progress bars in the Render Manager. Without it, progress still shows as a hatched bar, updated on each refresh.

Tested on: Windows and Linux (macOS not tested yet).


Installation
------------

1. Copy the Nukomfy folder into your ~/.nuke/ directory.

2. Add the following line to your ~/.nuke/menu.py:

    import Nukomfy

3. Restart Nuke. The Nukomfy menu will appear in the menu bar.

4. On every ComfyUI instance, install ComfyUI-Nukomfy-Suite (https://github.com/francescolorussi/ComfyUI-Nukomfy-Suite) (see the repo for installation instructions).

Optional: websocket-client

To enable live progress bars, websocket-client must be importable from the Python that Nuke runs. It is pure Python and needs Python 3.9 or newer, which every supported Nuke version provides.

Option A: install into Nuke's Python (recommended)

Open a terminal (Command Prompt on Windows) and run, replacing <version> with your installed Nuke version:

    # Linux / macOS
    /usr/local/Nuke<version>/python3 -m pip install websocket-client

    # Windows (run the prompt as administrator)
    "C:\Program Files\Nuke<version>\python.exe" -m pip install websocket-client

Option B: bundle the source on Nuke's plugin path

If you cannot write to Nuke's Python, put the package on Nuke's plugin path instead:

1. Download the Source code (zip) of the latest release (https://github.com/websocket-client/websocket-client/releases) (e.g. v1.9.0).

2. Extract it and keep the whole websocket-client-1.9.0/ folder (the importable websocket/ package is inside).

3. Add that folder to the plugin path from ~/.nuke/init.py:

    nuke.pluginAddPath('/path/to/websocket-client-1.9.0')


Documentation
-------------

The full user guide is included as Nukomfy-User-Guide.pdf.
Online version: https://github.com/francescolorussi/Nukomfy/blob/master/USER_GUIDE.md
