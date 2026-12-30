[🇷🇺 Русский](README.md) · 🇬🇧 English

# Agent Hub

Run a personal workspace for projects, tasks, chats and agent checks in a local Incus container. The interface and interactive installer are in Russian. Version 0.2.0 supports Linux and uses the MIT license. No accounts, personal data, private dashboard or model subscriptions are included.

## Start offline

This local build is version 0.2.0. From the directory containing the archive and checksum file, run `sha256sum -c SHA256SUMS` and `tar -xzf agent-hub-0.2.0.tar.gz`. Run the commands below from the extracted directory containing `hubctl`.

Use Python 3.12+, Git and an [initialized local Incus server](https://linuxcontainers.org/incus/docs/main/howto/initialize/) with a storage pool. Install [restic](https://restic.readthedocs.io/en/stable/020_installation.html) for encrypted transfers. Use your regular Linux account.

```sh
incus list local:
./hubctl install --dry-run
./hubctl install
./hubctl doctor
./hubctl open
```

The host downloads Ubuntu 24.04 on first use. The default guest has two CPUs, a 2 GiB memory limit, no network interface and no host mounts. Choose another pool with `--pool NAME`. To reuse a trusted cached image pass `--image local:FULL_FINGERPRINT`. The installer refuses to replace existing guests. The interactive equivalent is `./hubctl`, option 1 for a fresh workspace or 2 for a verified restore directory.

### Configure a new guest

Run `./hubctl` in a terminal. Select 1 for a new guest, 2 to restore a verified directory without symlinks or parent traversals, or 8 to preview settings without installation. Enter a new name. The following settings apply only to this installation.

| Setting | Default | Command line |
|---|---|---|
| 1 · CPU count | 2 | `--cpu 4` |
| 2 · Memory in GiB | 2 | `--memory 8` |
| 3 · Toggle networking | Off | `--online` |
| 4 · Storage pool | Offline default, online from profile | `--pool fast` |
| 5 · Ubuntu 24.04 image | `images:ubuntu/24.04` | `--image local:FULL_FINGERPRINT` |

Use positive whole numbers for CPU and memory. For trusted images use local: or images: followed by a full 64-character fingerprint. Use `-` to reset the image or pool. Enter keeps a field unchanged. In the settings menu, 0 cancels and Enter proceeds to the summary. Confirm with y to install. Option 8 exits after the summary. Host directories and keys stay disconnected. Preview validates settings and input data. Installation checks the actual pool, image and permissions. Main menu option 3 shows effective limits and guest status.

```sh
./hubctl install --dry-run --name agent-hub-work --cpu 4 --memory 8 --pool default
```

Check pool names with `incus storage list local:` if allowed.

Keep the terminal open. Use Chrome or Firefox with direct access to *.localhost. The local link carries a private access key. Ctrl+C closes browser access. Stop and restart the guest with `./hubctl stop` and `./hubctl start`.

Create a project called Demo, a task and a chat. Save a note and refresh. In another terminal run the following commands.

```sh
./hubctl rules --project Demo
./hubctl demo
./hubctl monitor
```

Rules cover goals, acceptance, roles, recovery and handoff. The tool creates missing AGENTS.md, CLAUDE.md and GEMINI.md without overwriting existing instructions. Expect one successful and one blocked example without any provider calls. The monitor lists the latest 100 runs and flags runs waiting over three minutes. Panel hooks run automatically. The optional [strict JSON hook](docs/hooks.md) must be connected by a compatible client.

## Accounts and privacy

Use `./hubctl install --online --name agent-hub-online` for a separate connected workspace. Supply the same name to each subsequent command. The default Incus profile must provide managed networking and a root disk. If the profile check fails after creation, the guest remains stopped and retains its name. Choose a free name for the next installation. Use `./hubctl shell --name agent-hub-online` to install and authenticate clients as the guest user. Executables must be in ~/.local/bin, /usr/local/bin, /usr/bin or /bin. Codex, Claude Code and Pi can answer in the panel using restricted tools. Gemini CLI, OpenCode, Antigravity and ZCode require manual use. The [client guide](docs/tools.md) includes ai-r and Session Watch as optional tools.

Connected clients can send selected history and data to providers. Clients share a guest account and may read across projects. Containers share the host kernel. Use independent trusted hosts, accounts, storage and keys for separate owners. Share this repository URL only.

## Grouped project directory

Use `--agents-root` for a checkout containing `hub/`, `dashboard/`, `session-watch/`, `ai-r/` and `installer/`. For a hub installed in a physical `~/.agents` directory, a direct owner-created link at `~/dev/agents/hub` is supported. Keep the repository, password file and restore destination outside both trees. Select each component by its stable key: `hub`, `hub-dashboard`, `session-watch`, `ai-r` or `agent-hub`. Selecting `hub` includes the [documented owner data](docs/backup.md) such as tasks and chats. Other components include their selected working files with the usual exclusions.

```sh
./hubctl backup inspect --agents-root "$HOME/dev/agents" --project hub-dashboard
./hubctl backup save --agents-root "$HOME/dev/agents" --project hub --project hub-dashboard \
  --previous-root "hub-dashboard=$HOME/dev/hub-dashboard" --repo "$repo" --password-file "$key"
```

Prepare `repo` and `key` as described under Transfer. For sessions referencing a former project location, supply its old absolute path with `--previous-root`. The mapping stores the path hash. Use `--previous-root "hub=$HOME/.agents"` for the hub's own chats. Restore into an empty directory outside the checkout with `backup restore`.

## Transfer

Finish active work and stop writing before export. Export briefly stops the panel service. Use an unused output path. Keep the plaintext export private. Use a separate mounted drive for the repository and a separately stored password file with mode 0600. Replace sample paths below. Initialize restic only once.

```sh
./hubctl export --target "$HOME/hub-export"
./hubctl backup inspect --home "$HOME/hub-export" --all-projects
./hubctl backup plan --home "$HOME/hub-export" --all-projects
repo=/media/backup/hub
key=/secure/restic-password
restic -r "$repo" --password-file "$key" init
./hubctl backup save --home "$HOME/hub-export" --all-projects --repo "$repo" --password-file "$key"
restic -r "$repo" --password-file "$key" check --read-data
```

Save the full snapshot ID. On a new computer restore into a new directory and verify the counts, a task, a previous message and a new note after reload.

```sh
repo=/media/backup/hub
key=/secure/restic-password
snapshot_id=FULL_SNAPSHOT_ID
./hubctl backup restore --repo "$repo" --password-file "$key" --snapshot "$snapshot_id" --target "$HOME/verified"
./hubctl install --name agent-hub-restored --from-dir "$HOME/verified"
./hubctl open --name agent-hub-restored
```

Unmatched chats appear in the archive. Keep Git history, provider access, installed clients and OS settings separately. Verify an independent restore before erasing a device. See the [backup guide](docs/backup.md) for exclusions and the [optional private dashboard](docs/owner.md) for read-only import prerequisites. For upgrades restore into a separate guest and retain the old instance until verification.

Run `python3 -B -m unittest discover -s tests` with local sockets available. The optional Pi test uses the executable selected by HUB_TEST_PI_CLI and a local simulated provider.
