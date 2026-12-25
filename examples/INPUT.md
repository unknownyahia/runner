# Files that tasks may read

Put files or folders here. In a task, `reads: notes.md` means `~/arche/input/notes.md`.

The runner gives each agent a copy. The files here are never changed.
To let tasks read from another folder, add it to `roots` in `~/arche/SETTINGS.json`.
