[🇷🇺 Русский](README.md) · 🇬🇧 English

# Agent Hub

Run a personal workspace for projects, tasks, chats and agent checks in a local Incus container. The interface and interactive installer are in Russian. The first release supports Linux and uses the MIT license. No accounts, personal data, private dashboard or model subscriptions are included.

## Start offline

Use Python 3.12+, Git and an [initialized local Incus server](https://linuxcontainers.org/incus/docs/main/howto/initialize/) with a storage pool. Install [restic](https://restic.readthedocs.io/en/stable/020_installation.html) for encrypted transfers. Use your regular Linux account.

```sh
incus list local:
incus storage list local:
git clone --branch v0.1.0 https://github.com/pro-target/agent-hub.git
cd agent-hub
./hubctl install --dry-run
./hubctl install
./hubctl doctor
./hubctl open
```

The host downloads Ubuntu 24.04 on first use. The default guest has two CPUs, a 2 GiB memory limit, no network interface and no host mounts. Choose another pool with `--pool NAME`. To reuse a trusted cached image pass `--image local:FULL_FINGERPRINT`. The installer refuses to replace existing guests. The interactive equivalent is `./hubctl`, option 1 for a fresh workspace or 2 for a verified restore directory.

Keep the terminal open. Use Chrome or Firefox with direct access to *.localhost. The local link carries a private access key. Ctrl+C closes browser access. Stop and restart the guest with `./hubctl stop` and `./hubctl start`.

Create a project called Demo, a task and a chat. Save a note and refresh. In another terminal run the following commands.

```sh
./hubctl rules --project Demo
./hubctl demo
./hubctl monitor
```

Rules cover goals, acceptance, roles, recovery and handoff. The tool creates missing AGENTS.md, CLAUDE.md and GEMINI.md without overwriting existing instructions. Expect one successful and one blocked example without any provider calls. The monitor lists the latest 100 runs and flags runs waiting over three minutes. Panel hooks run automatically. The optional [strict JSON hook](docs/hooks.md) must be connected by a compatible client.

## Accounts and privacy

Use `./hubctl install --online --name agent-hub-online` for a separate connected workspace. Supply the same name to each subsequent command. The default Incus profile must provide managed networking and a root disk. Use `./hubctl shell --name agent-hub-online` to install and authenticate clients as the guest user. Executables must be in ~/.local/bin, /usr/local/bin, /usr/bin or /bin. Codex, Claude Code and Pi can answer in the panel using restricted tools. Gemini CLI, OpenCode, Antigravity and ZCode require manual use. The [client guide](docs/tools.md) includes ai-r and Session Watch as optional tools.

Connected clients can send selected history and data to providers. Clients share a guest account and may read across projects. Containers share the host kernel. Use independent trusted hosts, accounts, storage and keys for separate owners. Share this repository URL only.

## Transfer

Finish active work and stop writing before export. Export briefly stops the panel service. Use an unused output path. Keep the plaintext export private. Use a separate mounted drive for the repository and a separately stored password file with mode 0600. Replace sample paths below. Initialize restic only once.

```sh
./hubctl export --target "$HOME/hub-export"
./hubctl backup inspect --home "$HOME/hub-export" --all-projects
repo=/media/backup/hub
key=/secure/restic-password
restic -r "$repo" --password-file "$key" init
./hubctl backup save --home "$HOME/hub-export" --all-projects --repo "$repo" --password-file "$key"
```

Save the full snapshot ID. On a new computer restore into a new directory and verify the counts, a task, a previous message and a new note after reload.

```sh
./hubctl backup restore --repo "$repo" --password-file "$key" --snapshot "$snapshot_id" --target "$HOME/verified"
./hubctl install --name agent-hub-restored --from-dir "$HOME/verified"
./hubctl open --name agent-hub-restored
```

Unmatched chats appear in the archive. Keep Git history, provider access, installed clients and OS settings separately. Verify an independent restore before erasing a device. See the [backup guide](docs/backup.md) for exclusions and the [optional private dashboard](docs/owner.md) for read-only import prerequisites. For upgrades restore into a separate guest and retain the old instance until verification.

Run `python3 -B -m unittest discover -s tests` with local sockets available. The optional Pi test uses the executable selected by HUB_TEST_PI_CLI and a local simulated provider.
