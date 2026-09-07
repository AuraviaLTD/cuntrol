# Reuse assessment

Inspected before building:

1. Earlier custom Mission Control: a small Node-built-ins dashboard with project
   cards, bounded host/git/OpenClaw status and a loopback server. Read-only and
   tied to the retired Mac/OpenClaw setup. Reused its low-dependency local-first
   approach and explicit project registry pattern; did not revive its services.
2. Installed Paperclip package (version 2026.817.0): status-cards, summary-slots,
   decisions, decision queues, attention and blocked issue interactions are
   present in the installed code. Status-card generation invokes a built-in
   summarizer. Decisions accept options, inputs, idempotency keys and continuation
   policy. Useful product/state concepts, but coupled to Paperclip's database,
   agent identity, issue attribution and wakeup machinery.
3. Existing bounded Codex CLI router: suitable for disposable restricted jobs,
   not for answering in the existing full-capability Desktop task. Kept unchanged.
4. Existing curated portfolio/Notion checkpoints: reused directly as the source
   of truth, preserving the sole writer and scheduled project ownership.

No distinct checkout or attributable patch set for the remembered Paperclip mod
was located. The installed feature-bearing package was inspected, so feature
presence is established; the cause of its past failed runs is not. No Paperclip
runtime was reactivated. No third-party source was copied into this repository.

Sources for follow-up interoperability:
- https://github.com/paperclipai/paperclip
- https://docs.paperclip.ing/experimental/status-cards/
- https://docs.paperclip.ing/guides/day-to-day/decisions/
- https://learn.chatgpt.com/docs/app-server

A separate Codex app-server must not take over a Desktop-owned task. The local
adapter discovers its existing owner and requests follower input instead. This
is a deliberately isolated experimental compatibility adapter; a supported
public transport remains preferable for wider distribution.
