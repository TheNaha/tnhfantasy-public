# rclone_tf.py was removed — DO NOT restore it

This file was deleted on 2026-09-27. It contained **live Google OAuth client
secrets, OAuth access/refresh tokens, and rclone crypt passwords in plaintext**,
committed to the repository and present in git history.

It was also dead code: nothing imported it, no Dockerfile copied it, no compose
service mounted it, and no workflow referenced it.

**The file is no longer recoverable from this checkout's history.** The history
was rewritten and no object contains `provider_containers/rclone_tf.py`; a
repo-wide object search returns only this document. This is a stronger state than
the one this page used to describe — but it also means the "was it really
unreferenced?" check cannot be repeated, only trusted.

## What still has to happen, and is not a code change

Removing the file does **not** invalidate the secrets. In order:

1. **Rotate the Google OAuth client secret** in the Google Cloud console.
2. **Revoke all three OAuth refresh tokens** (Google Cloud console, or
   `gcloud auth revoke`). A leaked refresh token is a permanent credential
   until it is revoked.
3. **Rotate the rclone crypt passwords.** Anything encrypted with the removed
   `password`/`password2` pair is unreadable without them, so decide first
   whether that data still matters.

## What is already done

- **History purge** — no revision in this repository contains the file (verified
  with a full object search, 2026-11-14).
- **Secret scanning in CI** — `.github/workflows/secret-scan.yml` runs
  `gitleaks/gitleaks-action` (manual dispatch only since the Actions billing
  limit; it no longer runs on pushes and pull requests to `master`).
- **No rclone references remain** in the working tree.

There is no `.pre-commit-config.yaml`; the scanner runs in CI only, and only
when started by hand, so a local commit can carry a secret until someone runs
the workflow.
