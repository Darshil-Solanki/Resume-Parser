# KEK rotation

1. Generate a key: `python -c "import os,base64;print(base64.urlsafe_b64encode(os.urandom(32)).decode())"`
2. Append it to `DOCUMENT_KEKS` (`k1:...,k2:...`) and set `DOCUMENT_ACTIVE_KEK=k2`. Deploy.
3. Run `python manage.py rotate_kek`. It re-wraps every DEK and reports `0 remaining`.
4. Take a fresh backup, then remove `k1` from `DOCUMENT_KEKS` and deploy again.

`BLIND_INDEX_KEY` and `AUDIT_HASH_KEY` are not rotated in place:
- Rotating `BLIND_INDEX_KEY` requires recomputing hashes from decrypted values; this is planned as a command.
- Rotating `AUDIT_HASH_KEY` starts a new chain. Record the cut-over in the audit log first.
