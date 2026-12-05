# QQ bot source layout

This branch contains the current QQ adapter and the ATRI core modules required by it. The desktop application and unrelated platform adapters are outside this release scope.

- QQ adapter: `src/platforms/qq/atri_qq_bot/`
- Shared ATRI core: `src/atri_bot/`
- Platform contracts and shared runtime: `src/foundation/`
- QQ media and analysis capabilities: `src/capability/`
- Maintained QQ plugins: `src/platforms/qq/plugins/`

Runtime account configuration, tokens, message history, and generated state belong in local data directories and must not be committed. External QQ hosts and third-party plugins are installed and managed separately; their source snapshots are not bundled here.

Install the Python package with `python -m pip install .`. Optional AstrBot integration dependencies are listed in `src/platforms/qq/requirements-astrbot.txt`.
