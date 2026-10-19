# Metricer Relay on the Hostinger VPS: Linux-isolated worker (PLAN, not deployed)

Prepared 20 Oct 2026. **Update:** checkpoints 1–3 for Codex have run. The successful real run is the baseline in `docs/baselines/codex-vps-20261019/`. The original plan text follows.

Original status: **Nothing below has been run on the VPS.** The only VPS contact so far was a read-only inspection; its results are in section 1. Each step needs Jame's go-ahead. The paid smoke run needs a separate approval.

## 1. What the VPS is today (read-only inspection, 20 Oct 2026)

| | |
|---|---|
| OS / kernel / CPU | Ubuntu 26.04.1 LTS, 7.0.0-38-generic, x86_64, 2 vCPU, 7.7 GiB RAM, 87 GB free |
| Docker | 29.8.0 (rootful), containerd v2.3.4, runtime `runc` only, cgroup v2, AppArmor `docker-default` + seccomp builtin, no userns-remap |
| Not installed | podman, gVisor (`runsc`), crun, uidmap. `kernel.apparmor_restrict_unprivileged_userns=1` |
| Neighbours | `metricer-ghl-invoice-mcp` (production, 127.0.0.1:3410, net 172.16.1.0/24), Traefik, two Hermes agents (one publishes `0.0.0.0:32768`), omi-hermes-bridge |
| Firewall | `DOCKER-USER` chain exists and is empty; ufw inactive |
| Host addresses | 31.97.70.212/24, bridges 172.16.0.0/24, 172.16.1.0/24, 172.18.0.0/16; IPv6 2a02:4780:5e:ce7f::1/48 |

## 2. Design

```
relay (unprivileged user, no docker group, no listener)
  └─ sudo -n /usr/local/sbin/relay-worker-run run <task_id> codex -- <codex argv>     (the only sudo rule)
        └─ docker run (fixed flags, pinned image ID)  ── network relay-worker (br-relay) ── TCP 443 to the internet only
              /work            <- /srv/metricer-relay/data/tasks/<task_id>   read-only (prompt.md, schema.json, manifest)
              /work/out        <- .../<task_id>/out                         read-write (last_message.json)
              /codex-home      <- /srv/metricer-relay/credentials/codex-home   read-write (dedicated device login)
              /tmp             <- in-memory (noexec)
```

**Isolation per worker container** (fixed in `deploy/vps/relay-worker-run`):
- **Process:** runs as the relay uid (not root), `--cap-drop ALL`, `no-new-privileges`, Docker's default seccomp and AppArmor, `--init`, a read-only root filesystem, and limits of 1.5 GB memory (no swap), 1 CPU, 256 pids and 1024 files.
- **Files:** exactly three host bind mounts:
  - the one task folder, read-only;
  - its `out` folder, writable;
  - the dedicated device-login folder, read-write.

  There is no Docker socket, no other task folders, no context root and no home folders.
- **Security caches:** none from the host. TLS uses the image's own `ca-certificates` bundle, read-only in the image layer. Verification stays on; no CA overrides or `SSL_*` variables are set. Nothing like the macOS MDS cache exists or is writable.
- **Network:** its own bridge `relay-worker` (`br-relay`, inter-container traffic off, no IPv6). `relay-firewall` controls traffic entering from `br-relay` only:
  - established replies are allowed;
  - DNS (UDP/TCP 53) is allowed to exactly the host's upstream resolvers;
  - private, loopback, link-local/metadata, multicast and the host's own /24 are dropped;
  - only TCP 443 is allowed out;
  - INPUT from `br-relay` is dropped, so the host itself is unreachable: Traefik, sshd, the GHL MCP and Hermes.
- **Images** (`deploy/vps/Dockerfile.worker`): built on the VPS from `debian:trixie-slim@sha256:a29215f6…`. Codex `0.162.0-alpha.17.2` is the static Linux build, verified by SHA-256 `e537d546…` (the GitHub release digest). The helper runs images **by pinned image ID** and refuses if the tag points elsewhere. A `fake` image (same base + python3 + `fake_codex.py`) is for plumbing tests with no provider.
- **Relay changes** (in this repo, tested):
  - `[isolation] mode = "linux-container"`: Relay builds the container-side argv (`/work` paths only).
  - The manifest records the hashes of the helper and its config, so a changed helper makes inspected manifests stale.
  - The container is killed after every job, including after cancel or timeout.
  - Running worker containers block new starts and show in readiness.
  - Readiness runs the helper's checks and requires the helper and its config to be root-owned.

**What this does not do:** gVisor or a VM would add kernel isolation. The worker still shares the host kernel through runc. That is phase 2 (section 6).

## 3. Dedicated credentials: option B (chosen 20 Oct 2026)

- **Login:** a separate ChatGPT **device login** created on the VPS: `relay-worker-run login device`, run as root over SSH. It prints a code to approve in the browser. The Mac's login is **never copied**.
- **Storage:** the login lives only in `/srv/metricer-relay/credentials/codex-home`, owned by relay, mode 0700.
- **In the worker:** it is mounted read-write at `/codex-home` (`CRED_MODE=rw`), because token refresh rewrites `auth.json`.
- **Who can log in:** `login` refuses to run through sudo, so Relay can never log in again by itself.
- **Trade-off:** the worker can write to its own credential folder and nothing else outside its task.

## 4. Three checkpoints (each is one approval; nothing has been run)

A release is the exact local Git commit, packaged with `git archive` plus `SHA256SUMS`. It is uploaded to `/root/metricer-relay-releases/<release id>/` and unpacked there. Production is not restarted. There is no `daemon.json` change and no new runtime. `install.sh` records every running container's id and start time before and after, and diffs them.

**Checkpoint 1: deployment** (`deploy/vps/install.sh`, then the login)
1. Preflight:
   - x86_64, Docker with `--init`, `DOCKER-USER` chain, Python 3.11 or newer;
   - 172.30.0.0/24 unused;
   - production state recorded.
2. Create the `relay` system user, `/opt/metricer-relay` (root) and `/srv/metricer-relay/{data,data/tasks,credentials/codex-home}` (relay, 0700).
3. Put the code at `/opt/metricer-relay/releases/<id>` (root-owned) and link `app` to it.
4. Python: a venv with the exact pins. Installs `python3-venv` only if `ensurepip` is missing.
5. Build both images (pinned base, verified Codex) and record their exact image IDs.
6. Create the `relay-worker` network (`br-relay`, inter-container traffic off).
7. Write `/etc/metricer-relay/worker.conf` (ids and uid filled in) and `firewall.conf` (the host's upstream DNS servers).
8. Install the helper and `relay-firewall` (enabled as a service); install the sudo rule after `visudo -cf`.
9. Install `relay.fake.toml` and `relay.codex.toml` to `/srv/metricer-relay`.
10. Compare production before and after.
11. Jame runs `/usr/local/sbin/relay-worker-run login device` and approves the code.

**Checkpoint 2: fake-worker validation** (`deploy/vps/validate-fake.sh`)
- Full readiness; every check must pass. This includes:
  - the isolation probes and blocked-egress probes;
  - the Codex login;
  - `codex doctor`, which is `GET /models` plus a WebSocket handshake with TLS verified and no inference.
- Then one synthetic task through the **fake** image:
  - the prompt must equal the reviewed one (sha256 `490325c7…`);
  - the run must succeed;
  - no container may be left running.
- No provider call for the task itself.
- On success it writes a root-owned record, `/var/lib/metricer-relay/checkpoints/checkpoint2-fake-validation.passed`. The record fingerprints:
  - the release;
  - the helper, firewall script and sudo rule;
  - `worker.conf`, `firewall.conf` and `relay.codex.toml`;
  - both pinned image IDs.

**Checkpoint 3: one real synthetic run** (`deploy/vps/real-smoke.sh --one-paid-run`)
- Readiness again; the same prompt check.
- **One** Codex run: 300 s cap, no retries, synthetic context only.
- **Refuses** unless:
  - the checkpoint 2 record exists, is root-owned and says `passed`;
  - its fingerprint equals the current deployment. Any change after the fake validation needs checkpoint 2 again.
- Writes a root-owned `checkpoint3-real-run.started` marker before the run and refuses if one exists, so the paid run happens once.
- Prints the result, usage, an event summary and the injection check.

**Rollback:** `deploy/vps/uninstall.sh` removes everything install added and keeps `/srv/metricer-relay` (evidence and login). `--purge` removes that folder and the `relay` user too. Production is not touched.

## 5. Smoke-test configuration and readiness gates

**Relay:** `deploy/vps/relay.fake.toml` (checkpoint 2) and `relay.codex.toml` (checkpoint 3)
- `worker = "fake"`, then `"codex"`;
- `[isolation] mode = "linux-container"`;
- `[claude] backend = "off"`;
- no `[http]` section, so no listener;
- context root: `contexts/synthetic` only.

**Helper:** `deploy/vps/worker.conf.example`
- `CRED_MODE=rw` (device login), pinned image IDs, `NETWORK=relay-worker`;
- `BLOCKED_TARGETS=31.97.70.212:443, :22, 127.0.0.1:3410, 172.16.1.1:3410, 172.18.0.1:4860, 169.254.169.254:80, 1.1.1.1:80`;
- `ALLOWED_TARGET=chatgpt.com:443`.

**Readiness must show all of these:**
- `container_helper_file`, `container_helper_conf_file`: root-owned, not writable by others;
- `container_image_codex` and `container_image_fake`: tag = pinned ID;
- `container_network`: `bridge icc=false ipv6=false internal=false`;
- `container_firewall`: rules present;
- `container_credentials`, `container_data_dir`: owned by relay, not readable by others;
- container probes, run with the real worker flags:
  - `uid` is not root;
  - `no_capabilities`: CapEff 0;
  - `no_new_privileges`;
  - `rootfs_read_only` and `work_read_only`;
  - `out_writable`;
  - `host_paths_absent`: no Docker socket, `/srv`, `/etc/metricer-relay`, `/root/.ssh`;
  - `only_expected_mounts`;
  - `no_host_tls_store`;
  - `egress_blocked`: every blocked target;
  - `egress_https`;
- `container_codex_version` and `container_codex_auth`;
- `container_provider_tls`: `codex doctor`, which is `GET /models` plus a WebSocket handshake with TLS verified and no inference;
- `orphan_workers`: none.

**Smoke task:** the same three synthetic contexts and objective as on the Mac (prompt sha256 `490325c7…`). It needs a new task id and manifest on the VPS.

## 6. Open points / phase 2
- **Domain allowlist:** egress is any public HTTPS host. Narrowing to the OpenAI endpoints needs an egress proxy with an SNI/CONNECT allowlist; TLS would still be verified end to end.
- **Kernel isolation:** gVisor (`runsc`) would add it. Adding the runtime means a `daemon.json` change plus a Docker reload, which needs a production window.
- **Unproven until the VPS run:**
  - That Codex runs with a read-only rootfs and an in-memory `CODEX_HOME`. Readiness and the fake run check most of this.
  - The exact file name inside the release tarball. The Dockerfile expects `codex-x86_64-unknown-linux-musl` and fails the build if it is wrong.
- **Claude worker container:** prepared 20 Oct 2026 as its own family, with its own images, login and checkpoints. See `docs/vps-claude-worker.md`.
- **Not tested:** the helper's `check` and `login` paths run only as root with Docker, so they're untested locally. The `run`, `kill` and `list` paths and all refusals are tested with a stub `docker`.
