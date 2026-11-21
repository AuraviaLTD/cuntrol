# Coding GPU: RunPod + Cuntrol + OpenCode

Installed entry points:

- Backend: `http://127.0.0.1:18882/coding-gpu`, also linked in the Cuntrol navigation.
- CLI: `~/.local/bin/coding-gpu` (same private journal and provider adapter as the backend).

## Use

Choose a model and duration, click **Verfügbarkeit & Preis prüfen**, then the button
showing the maximum USD hourly rate. This last click orders a billable GPU. The
quote is valid for three minutes. A fresh provider check runs before creation.
GPU provisioning, image download, weight download and warmup are already billable.
Select a project below `~/git` before starting. With **OpenCode beim Start automatisch öffnen** selected, the start click reserves a clearly labelled waiting tab. Once `/v1/models` confirms the model, that tab navigates to the authenticated OpenCode IDE. For an already starting pod, use **Bei Bereitschaft öffnen**. If pop-ups are blocked, the page provides an explicit IDE link. Alternatively, use the built-in chat. No coding turn is submitted automatically.
The project directory is accessible to OpenCode; commands and edits require its
normal permission approval. Prompts and selected code context go to the rented
model, even though repositories and OpenCode session storage remain local.

One-command start with an explicit hourly limit (this orders a billable GPU):

```sh
coding-gpu up --preset efficient --minutes 60 --max-usd-hour 5.31
```

It obtains a fresh quote and refuses if the current rate exceeds this limit.
Alternatively, review the quote first (quotes/status do not order anything):

```sh
coding-gpu quote --preset efficient --minutes 60
coding-gpu start --quote QUOTE_ID_FROM_PREVIOUS_COMMAND --max-usd-hour DISPLAYED_RATE
coding-gpu status
coding-gpu extend --minutes 30 --max-usd-hour 5.31
coding-gpu ide --directory /home/veit/git/PROJECT
coding-gpu stop
coding-gpu delete --confirm-delete
```

RunPod bills on-demand compute and this temporary container disk **per second**, although rates are shown per hour. There is no whole-hour renewal. The provider requires enough credits for at least one hour to launch a pod. See https://docs.runpod.io/pods/pricing.

**Verlängern** offers +15/+30/+60/+120 minutes, shows the added estimate and new stop time, and adds the selected time to the existing deadline. Maximum remaining time is eight hours. It neither creates nor restarts a pod. Exact pod/name, expected deadline, existing price cap and live provider state are checked under the shared lock. Expired/stopping/stopped sessions cannot be extended. Concurrent/double/stale requests fail rather than extending twice. The independent reaper rechecks the current deadline under the same lock before stopping. Extension is an estimate at the approved rate; stopping still depends on the reaper and provider connectivity.

Use **Benachrichtigungen aktivieren** and allow the native browser prompt once. A notification fires only after the actual model endpoint is ready, deduplicated per pod across polls and reloads. Keep the Coding GPU tab open, including in the background; closing it or the browser disables this readiness polling. Browser/OS background restrictions can delay delivery. Notification clicks return to Coding GPU. No project paths, messages or API keys appear in the notification.

The same notification setting also warns at 10 and 5 minutes before the planned
automatic stop, including while the model is still starting. Warnings are
deduplicated by pod, deadline and threshold across polls, tabs and reloads.
Extending replaces the deadline: warnings then follow the new stop time.
If polling resumes with less than five minutes left, only the urgent warning
appears; stopped pods and elapsed deadlines produce no countdown alerts.
They use successful status polls (normally every 15 seconds), so the tab must
remain open and browser/background throttling may delay delivery. Clicking a
warning opens Coding GPU to extend manually; it never extends or restarts a pod.

The status page shows elapsed/remaining time and the last recognized provider startup phase (image, download, weight loading, kernel warmup or a startup error). Log text is mapped to fixed labels; raw logs and launch arguments are not returned to the browser. Provider log outages leave the last known stage in place, labelled with its evidence time.

CLI `ide` starts a separate authenticated loopback OpenCode web instance on
port 18947 in the foreground. Its browser password stays in the private profile;
the command prints the file reference, never the password. The backend uses the
existing Cuntrol session through an authenticated loopback proxy on port 18946.
When opened over HTTPS, the browser keeps the current hostname and uses HTTPS
port 9443, e.g. `https://cuntrol.lol:9443/`. OpenCode needs its own origin root
for assets, APIs, event streams and WebSockets. The installed Caddy front door
binds only the existing Tailscale address, reuses the domain's certificate, and
forwards this port to the authenticated loopback proxy. The existing host-only
HttpOnly/Secure session cookie also applies on that port; no second login or
password in the URL is needed. Foreign Origins, cross-site requests and writes
without the IDE Origin are rejected. Additional HTTPS hostnames need the same
explicit front-door mapping; changing a link alone does not create one.
Local HTTP access keeps the existing 127.0.0.1/localhost port 18946 route.
The installed domain route is in `~/.config/paperclip-proxy/Caddyfile`; the
sanitized reusable block is `examples/coding-ide.Caddyfile`. Roll back by
removing only that site block and restoring the previous link construction,
then gracefully reloading Caddy. Do not restart Cuntrol while an IDE is active.
Existing Claude/Kimi profiles and provider auth files
are not changed or imported. The RunPod profile has only the `runpod` provider,
sharing disabled, project configuration disabled, and permissions set to `ask`.

## Model presets, checked 18 October 2026

- `efficient`: official `Qwen/Qwen3-Coder-Next-FP8`, one H200 141 GB, 32K context,
  140 GB temporary container disk. Coding-focused 80B MoE / 3B active. Pinned
  revision `da6e2ed27304dd39abadd9c82ef50e8de67bdd4c`.
- `quality`: official `zai-org/GLM-5.3`, eight H200s, 64K context, 1000 GB temporary
  container disk. Higher-resource quality preset, not a claim of universally best
  measured performance. Pinned revision `ba32f8c19c8738e2c57c71798c601d477a7bf844`.
  No eight-H200 offer was available at the read-only provider check. The UI fails
  closed instead of silently renting another machine. Its custom model license
  is linked in the price review.

Both use the verified Docker Hub vLLM v0.29.0 image index digest
`sha256:c2914767605584b6d8f45686b82de173ecc99e781897aa3d0a66dacd72c51ae1`.
Model parsers follow the publishers' recipes. These are deployment configurations,
not GPU-tested performance claims. Qwen was live-verified on an owner-started H200 on 19 October: authenticated readiness, a small Python response validated by AST, and a structured tool call. The tool and generated code were not executed. This is functional acceptance, not a coding-quality benchmark. GLM remains untested on a paid GPU. Context/concurrency settings intentionally bound initial
memory use; throughput and coding quality need the first real workload.

Sources:
- https://huggingface.co/Qwen/Qwen3-Coder-Next
- https://huggingface.co/Qwen/Qwen3-Coder-Next-FP8
- https://recipes.vllm.ai/zai-org/GLM-5.3
- https://docs.runpod.io/api-reference/pods/POST/pods
- https://docs.runpod.io/pods/pricing

## Cost and ownership controls

Only Secure Cloud on-demand GPU pods are allowed. No savings plans, networking
changes, persistent volumes, template changes or model-training jobs. Temporary
container disk is estimated at the documented $0.10/GB/month, using a 30-day month;
quote rounds the combined hourly cap upwards to cents. Quotes are USD before tax.
RunPod pricing can change. Actual returned prices are checked again; an absent or
excessive rate requests an immediate stop of the exact owned pod. This cannot
undo charges already incurred during provisioning. The API has no transactional
maximum-price field, so the displayed cap is enforced by precheck and postcheck,
not a guaranteed provider-side bidding limit.

The local systemd user timer `auravia-coding-gpu-reaper.timer` checks every minute
and requests stop at the selected deadline. Creation refuses if this timer is
inactive. It runs independently of Cuntrol and the browser, with persistent missed
runs. **The control machine must remain running and have connectivity.** It is
not a provider-enforced dollar budget or an SLA; a provider/network outage can
also delay stopping. The deadline includes startup. `GPU stoppen` stops compute
and discards temporary model downloads. `Pod löschen` removes that exact stopped
pod. No persistent storage is requested, so there is no deliberately retained
volume charge. Keep customer/project data out of the temporary container.

There is one active coding session journal. Before creation it records a unique
name, deadline and generated model-API key durably. Timeout/ambiguous create is
never retried. Recovery lists pods and matches that exact name, then checks the
returned ID/name and rate before allowing inference. Unknown/active state blocks
another order. Stop/delete verifies both ID and unique name. Enchant/FanClave
pods are never adopted by their names or labels. An unresolved unknown create
needs an exact provider inspection; no reset-and-create button is provided.

RunPod account key: existing Enchant host-file reference or explicit
`RUNPOD_API_KEY` / `RUNPOD_API_KEY_FILE`. No provider key is sent to the GPU, web
client, OpenCode config or logs. The generated inference-only key stays in private
0600 state/config files. The API has bearer authentication and TLS. No SSH port
is exposed. No registry write key or user account authentication is sent to pods.
Backend mutations use Cuntrol's existing cookie, Origin and CSRF checks. Every
CLI/backend mutation takes the same file lock.

Private runtime: `~/.local/state/auravia-coding-gpu/`; do not commit it.
Built-in chat history is saved locally after confirmed answers, not in a public
provider log. Chat requests are never automatically retried. Browser messages
are rendered as text, not HTML; prompt and tool authority remain separate.

## Verification and rollback

Unit/HTTP tests cover cost/auth/CSRF/owner boundaries, crash recovery, price drift,
exact-name reconciliation and deadline safety. Browser tests mock all GPU calls;
they do not constitute a paid GPU boot or a model-response quality test. An actual
isolated OpenCode server was checked: unauthenticated proxy 401; authenticated
health 200; connected providers only `runpod`; permissions `ask`; sharing disabled.
The original local IDE integration test dispatched no inference. A later live check on the existing owner-started Qwen pod confirmed a coding answer and a structured tool call, without modifying chat history. The first real startup exposed a command bug: the Python API-server entrypoint needs an explicit `--model`; the old positional argument left vLLM using its default model with the wrong revision and crash-looping. That command was repaired on the same pod with an in-place container restart; image, GPU, price, inference key and original deadline stayed unchanged. No second pod was rented.

Run:

```sh
.venv/bin/python -m unittest tests.test_coding_gpu tests.test_coding_gpu_http -q
node tests/coding-gpu-browser.cjs
systemctl --user status auravia-coding-gpu-reaper.timer
```

To remove this feature, first stop/delete the journalled pod and confirm provider
state. Only then disable/remove its reaper timer and CLI link. Remove the new
server hooks and new web files with care: this checkout already had unrelated
uncommitted changes. Do not reset whole files or stop unrelated services. Removing
this control UI does not stop a paid RunPod pod by itself.
