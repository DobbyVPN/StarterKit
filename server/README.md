# Key list receiver on the VPN server

The seller's bot is the only source of truth about who is served. It uploads the whole list of active keys to the seller's own VPN server, and the server applies it locally. Nothing leaves the server, and nothing is read back by the bot: the bot checks that each new subscription link opens.

## What is here

- `install.sh install --user <name> --key <bot public key>`: run once as root by whoever runs the server. The account name has no default: choose it and give it to the bot's owner with the host key. It is safe to rerun, and `uninstall` removes everything it added.
  - **The bot's SFTP account**:
    - chroot `/srv/dobby-bot`, no shell, no forwarding, its own key only (`/etc/dobby-keys/<user>.pub`);
    - `internal-sftp -u 0577` with an allowlist of requests: open, close, write, fsync, stat, realpath, rename;
    - `inbox/` has mode 0300, writable by the bot account only.
  - **`dobby-keys.path` + `dobby-keys.service`**: start the reconciler when `inbox/users.json` changes, and once at boot.
  - **Settings**: `/etc/default/dobby-keys`, including the Salt command.
- `ingress-jump.sh add --user <name> ...`: run on the seller's ingress when the VPN server is reachable only through it. It creates an account, named by `--user` with no default, that may only forward to the VPN server's SSH port.
- `dobby-keys-apply`: the reconciler. It uses Python 3 from the system and no extra packages.
- `tests/`:
  - `python3 -m unittest discover -s server/tests` runs the rules;
  - `sudo sh server/tests/e2e.sh <repo>` runs install, upload, rules, account limits and uninstall on a throwaway Linux machine. Salt is a stub that records its calls.

## The upload

```json
{"schema": 1, "generation": 1764633600, "users": ["65fd48d292a44bc190889e31f6c97aff"]}
```

The bot writes `inbox/users.json.tmp` and renames it to `inbox/users.json`. Listed keys are served, omitted keys are revoked.

The reconciler:
- takes a private copy (never following a link, a regular file only, at most 4 MB);
- **refuses**, logs to the journal and changes nothing when:
  - the JSON is invalid;
  - the fields are other than `schema`, `generation`, `users`;
  - `schema` is not 1;
  - a key is not 32 lowercase hex characters, or appears twice;
  - the list is empty: that is a reinstalled bot with an empty database. When every subscription really ends, the bot lists a service key that no user holds instead;
  - the generation is older than the last accepted one;
  - the generation is the same but the list differs.
- does nothing for an identical repeat;
- **otherwise** writes `/etc/dobby/guests/users.json` atomically and runs Salt. A failed Salt run is logged with its exit code and retried on the next upload or at the next start.
- runs one at a time (flock). The upload is data only: no key is used as a path, a command or a template.

## Proposed interface to Salt (to accept or change)

1. **Input.** The state `guests.accounts`, run by `salt-call --local --retcode-passthrough state.apply guests.accounts`, reads the bot's users from `/etc/dobby/guests/users.json`:

   ```json
   {"generation": 1764633600, "users": ["<key>", ...]}
   ```

   The file is always complete and already validated.
2. **Token.** The token in the subscription link is the key itself: `https://<host>/keys/<key>/dobby.toml`. The bot builds the link from the key and checks it opens.
3. **What the server generates.** Everything else a user needs (Xray uuid, Outline secret, log-upload login and password) is generated on the server and kept stable: an existing key gets the same values on every run.
4. **Revoking.** A bot key that is no longer in the file is revoked: its files and accounts are removed.
5. **The owner's users.** Users not from this file (the owner's own, from the pillar) are not touched.
6. **Speed.** The state should finish within a minute: after a minute without the link opening, the bot tells the seller to contact the team.
7. **Open: key length.** The bot's keys are 32 hex characters, while FFF tokens are 44. If Salt needs something else, it is one constant (`KEY_LENGTH`) here and in the bot.

## What the bot account still can do

Checked on Ubuntu 24.04, OpenSSH 9.6.

The bot account cannot:
- get a shell or run commands;
- forward ports;
- list `inbox/`, or read, delete or link files;
- reach anything outside the chroot.

What remains:
- **File metadata.** `stat` stays allowed, because SFTP clients need it to upload. So the bot can see whether a file exists in `inbox/` and its size and time.
- **Disk space.** It can create any files in `inbox/` and fill the disk: there is no quota. The reconciler reads only `users.json` and at most 4 MB of it. Files with other names are ignored and stay until root removes them; the bot itself cannot delete anything.
- **Opening a file.** `open` is allowed for writing, so the bot can also open an existing file. Reading is still impossible: the `read` request is refused, and uploads have mode 0200.
