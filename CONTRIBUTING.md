# Contributing to slotledger

Open an issue with expected behavior, actual behavior and a minimal example. Use a focused branch and add a regression test for fixes.

```sh
python -m unittest -v
```

Include the command output in the pull request. For interface changes include a narrow and wide screenshot. Document any checks you could not run.

## Data flow

```mermaid
flowchart LR
  Client --> API --> Transaction --> Database
```
