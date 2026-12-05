# Personal context

Drop `*.md` / `*.txt` files here with facts you want the assistant to use when it
drafts your suggested answers — e.g. your role, your team, current projects, product
names, acronyms, people you work with, and how you like to phrase things.

- **Contents are gitignored** (only this README and `.gitkeep` are tracked), so
  nothing personal is committed.
- Files are read in name order (this README is skipped) and sent to the model
  with every request. Restart the app after editing them.
- The panel header shows `notes: N files` when notes are loaded.
- There is a **hard cap** (`ai.max_context_tokens` in `config.yaml`, default
  2500, estimated at ~4 characters per token). Notes past the cap are cut off
  and the panel shows a warning, so keep the most useful facts near the top.
- No retrieval/ranking yet: everything here is fed as one block.

Example `context/me.md`:

```
Role: Backend engineer on the Payments team.
Current work: migrating the billing service to the new ledger API.
People: Priya (my manager), Sam (tech lead).
Style: concise, lead with the decision, avoid over-promising dates.
```
