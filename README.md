# dokploy-to-berthy

Move a [Dokploy](https://dokploy.com) project to [Berthy](https://github.com/fredimachado/berthy), one project at a time.

Two scripts do the reading and the drafting:

- **`dokploy-export`** runs on the Dokploy server. It collects everything a migration needs about one Dokploy project and writes it to a folder. It only reads: GET requests to the Dokploy API, read-only Docker commands, and files under `/etc/dokploy`.
- **`dokploy-draft`** runs on your machine. It turns that folder into a draft `.berthy/` folder (the manifest and one Compose file per Compose app), a `MIGRATION.md` checklist, and an optional secrets file for `berthy secret import`.

The deploy itself stays with you and the `berthy` CLI. The draft is a starting point: read its `MIGRATION.md` before you deploy anything.

These scripts are not part of Berthy. [REFERENCE.md](REFERENCE.md) explains where each piece of information comes from, how Dokploy concepts map to Berthy, and what can't be automated.

## Contents

- [Requirements](#requirements)
- [The whole migration, step by step](#the-whole-migration-step-by-step)
  1. [Export the project on the Dokploy server](#1-export-the-project-on-the-dokploy-server)
  2. [Draft the Berthy files](#2-draft-the-berthy-files)
  3. [Work through MIGRATION.md](#3-work-through-migrationmd)
  4. [Add the environment to the server](#4-add-the-environment-to-the-server)
  5. [Store the secrets](#5-store-the-secrets)
  6. [Start the tunnel](#6-start-the-tunnel)
  7. [Rehearse with dry runs](#7-rehearse-with-dry-runs)
  8. [Cut over](#8-cut-over)
  9. [Check the result](#9-check-the-result)
  10. [Retire the Dokploy copy](#10-retire-the-dokploy-copy)
- [Options](#options)
- [What the export folder holds](#what-the-export-folder-holds)
- [Limits](#limits)
- [Tests](#tests)

## Requirements

**On the Dokploy server:** Python 3.8 or newer (standard library only) and the Docker CLI. Stock Ubuntu 20.04 and later has both once Dokploy is installed. You need root, because the export reads `/etc/dokploy` and the Docker socket.

**On your machine:** Python 3.8 or newer, and the [`berthy` CLI](https://github.com/fredimachado/berthy). The draft reads the Compose files with PyYAML when it's installed. Without it, the draft works from the export's `docker compose config` output, so its Compose files come out in long form.

**Accounts and tokens:**

- A **Dokploy API key** whose user is an owner or admin. Create it in Dokploy under your profile settings, in the API/CLI section. A member sees less, and the export misses the backup destinations' keys.
- Optional: a **Cloudflare API token** with *Cloudflare Tunnel: Read*, so the export can read your tunnel's public hostnames. Without it the draft has no hostnames, and you add them by hand.

## The whole migration, step by step

The examples move a Dokploy project called **Shop** to a Berthy project `shop` with the environment `prod`. Replace `user@dokploy-box` with your SSH login on the Dokploy server.

Commands marked **server** run on the Dokploy server. The others run on your machine, in bash, Git Bash or PowerShell; where the two shells differ, both forms are given.

### 1. Export the project on the Dokploy server

Copy the export script to the server:

```bash
scp dokploy-export user@dokploy-box:~/
```

On the server, open a root shell. `sudo` drops environment variables, so run the export from inside the root shell rather than as `sudo python3 …`:

```bash
# server
sudo -i
read -rs DOKPLOY_API_KEY && export DOKPLOY_API_KEY          # paste the key, press Enter
read -rs CLOUDFLARE_API_TOKEN && export CLOUDFLARE_API_TOKEN  # optional; paste, press Enter
python3 /home/user/dokploy-export --list
```

`--list` prints every project, its environments and its services. Use the exact project name it shows.

For a first look, export without secrets. The folder then holds no secret values, and you can read it and share it safely:

```bash
# server
python3 /home/user/dokploy-export --project "Shop" --out /home/user/shop-export
```

For the real migration, add `--include-secrets`. The secret values then go into `secrets/`, a folder only you can read; the rest of the export still holds names only:

```bash
# server
python3 /home/user/dokploy-export --project "Shop" --include-secrets --out /home/user/shop-export
```

Give the folder to your own user so `scp` can read it, and leave the root shell:

```bash
# server
chown -R user: /home/user/shop-export
exit
```

Copy it to your machine, then delete it and the script from the server:

```bash
mkdir -p migrations && cd migrations
scp -r user@dokploy-box:~/shop-export .
ssh user@dokploy-box rm -rf shop-export dokploy-export
```

`scp -r` names the copy after its destination when the destination doesn't exist yet, so copy into an existing folder as above. Otherwise `inventory.json` ends up one level higher than you expect.

Open `shop-export/inventory.json` and read `warnings` and `gaps` at the end before going on.

### 2. Draft the Berthy files

```bash
python dokploy-draft shop-export --out shop-draft
```

It prints a summary such as `2 app(s), 2 job(s), 1 backup(s); 14 TODO(s), 0 blocker(s)` and writes:

| File | Contents |
|---|---|
| `shop-draft/.berthy/berthy.yml` | The Berthy manifest. |
| `shop-draft/.berthy/<app>.yml` | One Compose file per Dokploy Compose app or database. |
| `shop-draft/MIGRATION.md` | What became what, the TODO list (blockers first, then cutover steps, data, other), and every decision the draft made. |
| `shop-draft/berthy-secrets.env` | Only with an export made with `--include-secrets`. Exactly the secrets the manifest reads, one `NAME=value` per line. |

Check that the draft is a valid manifest:

```bash
berthy config validate -e prod --manifest-dir shop-draft/.berthy
```

`config validate` can pass with TODOs still in the files, so don't stop here.

### 3. Work through MIGRATION.md

Open `shop-draft/MIGRATION.md` and go through every item. The ones that come up most:

- **Blockers.** An application Dokploy builds from git needs a CI build that pushes to a registry first, because Berthy deploys images only. A Compose *stack* has no Berthy equivalent.
- **Plain values.** Without `--include-secrets` the export doesn't record env values at all, so the draft marks each plain variable `TODO`. Fill them in, or export again with `--include-secrets`.
- **Time zone.** Dokploy ran schedules and backups in UTC unless you set one. The draft keeps UTC, so cron lines mean the same as before. If you set `timezone:` to your own zone, check each `schedule`.
- **Cleanup jobs.** Dokploy schedules that only delete old files often duplicate a setting the app has, such as a log retention limit. Drop the job and set that instead.
- **Volumes of image apps.** Berthy names a role's volume `<project>-<env>_<name>`, so data in the old Dokploy volume doesn't carry over. Copy it during a stop window if it matters. Compose volumes carry over, because the draft keeps Dokploy's Compose project name.
- **Deploy order.** A role with a read-write volume deploys stop-first by default, with a short gap. `deploy.order: start-first` avoids the gap, and is safe when the app can share the volume with its next version for a few seconds (for example, log files appended in shared mode).

Then move `.berthy/` into the app's repository. Berthy finds `.berthy/berthy.yml` when you run commands from the repository root. Keep `berthy-secrets.env` out of the repository.

### 4. Add the environment to the server

From the app's repository:

```bash
berthy setup -e prod --host user@server --dry-run
berthy setup -e prod --host user@server
```

On a server that has no Berthy agent yet, add `--listen <private-address>:7710` to the first run. On a server whose agent already hosts another project, leave `--listen` out: setup adds the new environment beside the others and keeps the agent's address.

Setup saves an admin token for the new environment. Steps 5 to 8 need it.

### 5. Store the secrets

Import the drafted secrets file:

```bash
berthy secret import -e prod --dry-run < ../migrations/shop-draft/berthy-secrets.env
berthy secret import -e prod < ../migrations/shop-draft/berthy-secrets.env
```

PowerShell has no `<` redirection. Use PowerShell 7, whose pipe is UTF-8 (Windows PowerShell 5.1 turns non-ASCII characters into `?`):

```powershell
Get-Content -Raw ..\migrations\shop-draft\berthy-secrets.env | berthy secret import -e prod
```

Then the values the file can't hold:

- **Registry passwords.** Dokploy doesn't give them back, so create a new read-only token. Set it with `--registry` the first time:
  ```bash
  berthy secret set GHCR_TOKEN --registry ghcr.io -e prod
  ```
- **Values with line breaks**, from the export's `secrets/multiline/`: `berthy secret set NAME -e prod`, one at a time.
- **The Cloudflare token** for managed ingress, with *Cloudflare Tunnel: Edit* on the account and *DNS: Edit* on your zones. Berthy prints a link to a prefilled form:
  ```bash
  berthy secret set CLOUDFLARE_API_TOKEN -e prod
  ```

Check that nothing is missing:

```bash
berthy secret list -e prod --manifest-dir .berthy
```

Delete `berthy-secrets.env` and the export's `secrets/` folder once the secrets are stored.

### 6. Start the tunnel

Skip this step if no app has `hostnames`. Fill in `ingress.cloudflare.account_id` and pin `image` to a cloudflared release, then:

```bash
berthy ingress apply -e prod --dry-run
berthy ingress apply -e prod
berthy ingress status -e prod
```

This creates the tunnel and its connector. No hostname routes yet, so live traffic is untouched.

### 7. Rehearse with dry runs

Dry-run every app before changing anything, and read every line of each plan.

**A Compose app that Dokploy runs now** keeps its Compose project name, so Berthy takes over the running containers. The draft changes them (another network, no published ports, no `container_name`), so Berthy recreates them. For an app marked `stateful` (every Compose app with volumes, in the draft) that needs `--allow-recreate` and the admin token:

```bash
berthy deploy worker -e prod --allow-recreate --dry-run
```

Expect `recreate` for its services and `keep` for its volumes. If the plan would *create* a volume, stop: the project name doesn't match. Don't add `--adopt`. Adoption only records a project that would not change, and refuses this one.

**An image app** is a new Swarm service. Give it a real version tag, and add `--replace-existing` when it has hostnames, so Berthy may take over the DNS records the old tunnel uses:

```bash
berthy deploy api -e prod --version <tag> --replace-existing --dry-run
```

**A Dokploy database** becomes a Compose app on the old data volume. Dokploy's database service must be stopped before Berthy's first deploy, because both would open the same volume. `MIGRATION.md` names the service.

### 8. Cut over

Do one project at a time, and these steps back to back. Apps already on Berthy can't reach apps still on Dokploy by name, and the other way round, so keep the gap short.

1. **In Dokploy, turn off Auto Deploy** for every app of the project. Otherwise a push redeploys Dokploy's copy, and for a Compose app that lands on the containers Berthy just took over.
2. **Stop Dokploy's database services** of the project, if there are any.
3. **Deploy the apps** in dependency order: databases and other Compose apps first, then image apps. `berthy deploy` without an app name refuses `--allow-recreate` and `--replace-existing`, so deploy each app on its own:
   ```bash
   berthy deploy worker -e prod --allow-recreate
   berthy deploy api -e prod --version <tag> --replace-existing
   ```
   The image app's deploy waits for its health check, routes its hostnames through Berthy's tunnel and points the DNS records there. Dokploy's copy keeps serving until the records switch.
4. **In Dokploy, turn off the project's schedules and volume backups.** Berthy's jobs and backups replace them; with both on, every job runs twice.

### 9. Check the result

```bash
berthy ps -e prod
berthy ingress status -e prod
berthy logs api -e prod --tail 100
```

Open each hostname in a browser. Run each job and backup once, and check that each exits 0:

```bash
berthy job run <job> -e prod
berthy backup run <backup> -e prod
berthy backup list -e prod
```

### 10. Retire the Dokploy copy

Once the Berthy copy has run cleanly for a while:

- **Stop the old image apps in Dokploy.** Keep them for a few days as a way back, then delete them.
- **Never press Stop, Redeploy or Delete on a Compose app or database whose project name Berthy took over.** Dokploy runs `docker compose -p <name> stop`, `up` or `down` on that project, which acts on Berthy's containers, and Delete with "delete volumes" ticked removes the data. Leave those entries in Dokploy, with Auto Deploy off, until you retire the Dokploy server.
- **Remove the old tunnel routes** for hostnames Berthy now serves: in the Cloudflare dashboard, open the old tunnel and delete those public hostnames. **Keep the DNS records** if Cloudflare offers to delete them, because they now point at Berthy's tunnel.
- **Keep Dokploy's daily Docker cleanup off** while Berthy shares the server. It runs `docker image prune --all`, which removes the images Berthy keeps for rollbacks. The export's `dokploy.docker_cleanup_enabled` shows its state.
- **Remove old image-app volumes** with `docker volume rm` once you no longer need their data.

## Options

### dokploy-export

| Option | Meaning |
|---|---|
| `--list` | Print projects, environments and services, then exit. |
| `--project NAME` | Dokploy project name (any case) or id. |
| `--environment NAME` | Dokploy environment name or id. Needed when more than one environment of the project has services. |
| `--out DIR` | Folder to create. It must not exist or must be empty. Default `./dokploy-export-<project>-<time>`. |
| `--include-secrets` | Also write secret values to `<out>/secrets/`. |
| `--url URL` | Dokploy URL. Default `$DOKPLOY_URL`, else `http://127.0.0.1:3000`, where Dokploy listens on its own server. |
| `--api-key-file FILE` | Read the key from a file instead of `$DOKPLOY_API_KEY`. Never pass the key as an argument: arguments show in `ps`. |
| `--insecure` | Skip TLS verification of `--url`. |
| `--no-docker` | Read the API only. The inventory then lacks running images, health checks, ports, volumes and the deployed Compose files. |
| `--no-sizes` | Skip measuring volume sizes. |

Environment variables: `DOKPLOY_API_KEY` (required unless `--api-key-file`), `DOKPLOY_URL`, and `CLOUDFLARE_API_TOKEN` (optional, *Cloudflare Tunnel: Read*).

**Remote servers.** Dokploy can run apps on remote servers. The export reads Docker on the machine it runs on, so run it on each server that hosts apps of the project. `--list` shows which server each service runs on.

### dokploy-draft

| Option | Meaning |
|---|---|
| `--out DIR` | Folder to write. It must not exist or must be empty. |
| `--project NAME` | Berthy project name. Default: the Dokploy project name in lowercase letters and digits (`My Shop` becomes `myshop`). |
| `--env NAME` | Berthy environment. Default `prod` for Dokploy's `production`, else the Dokploy environment name. |

## What the export folder holds

| Path | Contents |
|---|---|
| `inventory.json` | Everything about the project, without secret values: applications, Compose apps, databases, env names and how each looks (secret or not, which service names it mentions), mounts, ports, domains, schedules, backups, destinations, registries, cloudflared connectors and their routes, host ports, the Dokploy settings that matter (version, time zone, Docker cleanup), and `warnings` and `gaps`. |
| `compose/<appName>/` | The Compose file as Dokploy deployed it (Dokploy rewrites the repository's file at deploy time), and `config.json` from `docker compose config --no-interpolate`. A secret written literally in a file becomes `<<secret:NAME>>`. |
| `docker/services/`, `docker/containers/` | `docker inspect` of the project's services and containers, with each `Env` entry cut to `NAME=<redacted>`. |
| `secrets/secrets.env` | Only with `--include-secrets`. One `NAME=value` line per value, with a comment saying where it came from. |
| `secrets/registry/NAME` | A registry password, for `berthy secret set NAME --registry HOST`. |
| `secrets/multiline/NAME` | A value with line breaks, to set by hand. |
| `secrets/files/...` | The content of Dokploy file mounts. |

The folder is created with mode 0700 and every file in it with 0600.

Equal secret values share one name. When a Compose app's `API_KEY` holds the same value as an application's `Api__Key`, the inventory lists one secret and both env entries point to it. `TUNNEL_TOKEN` and names that start with `BERTHY_` are reserved in Berthy, so the export files them as `DOKPLOY_TUNNEL_TOKEN` and so on.

## Limits

- Tested against Dokploy v0.30.5 on a live server and v0.31.8 from its source. Other versions may return a different API shape; the export stops with the endpoint that failed.
- Traefik features (paths, middlewares, redirects, basic auth) have no Berthy equivalent. The draft lists them in `MIGRATION.md`.
- Dokploy registry passwords can't be read back. Create new tokens.
- See [REFERENCE.md](REFERENCE.md) for the full mapping and what can't be automated.

## Tests

```bash
python -m unittest discover -s tests -v
python tests/make_fixtures.py          # rewrites tests/fixtures/ from the generator
python3 tests/smoke_real_docker.py     # read-only Docker calls against the local daemon
```

The tests run both scripts against two fixtures: `booking` (an image application with a volume, schedules and an R2 backup, plus a Compose app) and `shop` (an app Dokploy builds from git, a Dokploy Postgres with a database backup, shared variables, and a cloudflared Compose app). They check that no secret value appears outside the secrets files, on stdout or on stderr, plus the file modes, the format of the secrets files, and the draft's key decisions. When a `berthy` CLI is on the PATH, they also run `berthy config validate` on both drafts.

## License

MIT. See [LICENSE](LICENSE).
