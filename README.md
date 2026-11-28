# pi-desktop-patches

Small, reversible patches for [PI-Desktop](https://github.com/vastsa/PI-Desktop) that work around problems
outside PI's control, such as third-party API proxies that return slightly malformed responses.

Each patch:

- lives in its own folder with a README, a patch script and a test;
- modifies the installed application only after locating its exact target, and changes nothing otherwise;
- keeps a backup of every file it touches and can be reverted with one command;
- is idempotent, so running it twice is safe.

## Patches

| Patch | Problem | Tested on |
|---|---|---|
| [split-toolcall-fix](split-toolcall-fix/) | Tool calls from Gemini through some OpenAI-compatible proxies fail: one call is split in two (`Read` with no arguments, then an unknown tool named `tool`), or parallel calls are concatenated into one with invalid JSON arguments. | PI-Desktop 0.23.0, Linux |

## Important notes

- These are unofficial patches. They are not affiliated with or endorsed by the PI-Desktop project.
- Updating PI-Desktop replaces the patched files. Re-apply the patch after every update.
- Always restart PI-Desktop after applying or reverting a patch; the agent runtime is loaded only at startup.
- Where possible, report the underlying problem upstream as well. A patch here is a workaround, not a fix at the source.

## License

[MIT](LICENSE)
