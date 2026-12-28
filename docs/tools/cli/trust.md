---
title: "Trust Command"
description: "Record that you trust a project folder, so that Pipelex applies its .pipelex/ and its .env."
---

# Trust Command

Record that you trust one or more project folders. Until you do, Pipelex ignores the `.pipelex/` and the `.env` in them. [Project Trust](../../configuration/project-trust.md) explains why, what trust covers, and how to declare it in CI.

```bash
pipelex trust FOLDER [FOLDER...]
```

**Arguments:**

- `FOLDER` - A folder that directly holds a `.pipelex/` or a `.env`. Required: there is no default, so that you always name what you trust.

**Examples:**

```bash
# Trust one project
pipelex trust /home/me/invoices

# Trust the working directory
pipelex trust .
```

The decision is written to `trusted_folders.toml` in your home configuration directory (`~/.pipelex/`, or the directory `PIPELEX_HOME` names). To withdraw it, delete the folder's line from that file.

## Exit Codes

- `0`: every folder is trusted, including one that already was.
- `1`: a folder is not a directory, in which case nothing was recorded, or `trusted_folders.toml` could not be read or written.

## Related Documentation

- [Project Trust](../../configuration/project-trust.md) - What trust covers, and the `PIPELEX_TRUSTED_FOLDERS` variable
- [Init Commands](init.md) - `pipelex init --local` trusts the project it creates
