# FormSaathi demo (maximum three minutes)

## Recording sequence

1. **0:00–0:20 — honest startup.** Show `docker compose up`, open the landing page, point out “Ab Forms bhi bol sakenge,” the independent-prototype disclaimer and the small no-key AI notice.
2. **0:20–0:55 — employee publish.** Enter as the demo official, show server-derived metrics, upload a short self-authored practice PDF, review extracted source/fields, edit one explanation, confirm review and publish. Mention that Maya pre-generation is queued and never blocks publishing.
3. **0:55–1:55 — citizen voice journey.** End the employee session, start as a citizen, choose the new form, focus the question box and use real Wispr Flow dictation for “Yeh kya bharna hai?”. Review the inserted transcript, send it, show the grounded answer and play actual Maya audio when ready. Focus the separate answer box, dictate a value, save it, hear or show safe readback, confirm and advance. Do not describe the FormSaathi UI as recording audio.
4. **1:55–2:25 — prepare and print.** Complete required fields, open Review, confirm completion and show print preview with “Prepared with FormSaathi — not submitted to a government department.”
5. **2:25–2:50 — complaint loop.** Raise a field-confusion FormSaathi ticket. Either explicitly confirm reviewed guidance solved it or return as the employee, add a documented response and resolve it. Show the real notification/unread update.
6. **2:50–3:00 — truth and limits.** State that Wispr and the optional LLM are external, Maya is the only voice provider, sample forms are not official, and live government submission is out of scope.

Use live Wispr dictation and audible Maya output in the recorded voice segment. Demo transcript injection, if used for rehearsal, must be labeled and must not be presented as live voice.

## Submission checklist

- [ ] Public GitHub repository contains source, sample assets, Docker configuration, tests, README and this demo guide.
- [ ] `git grep`/secret scanner finds no API keys, passwords, citizen records or private source documents.
- [ ] Fresh machine: `docker compose up` works without `.env`; app becomes healthy without waiting for TTS.
- [ ] `docker compose up --build` also works.
- [ ] Actual pytest output and Docker health output are captured; no unrun check is described as passed.
- [ ] Maya first-start download, warm-up JSON, CPU/RAM and cold/warm latency are recorded on the demo hardware.
- [ ] Live Wispr is tested on the recording platform and the actual configured shortcut is visible or stated.
- [ ] YouTube demo is public or unlisted and within the event limit.
- [ ] Pitch-deck PDF covers problem, two users, architecture/dependencies, privacy, limitations and a realistic launch plan.
- [ ] Any live link is optional and clearly marked as a prototype; no official endorsement is implied.
- [ ] Upstream Maya/ROCmFPX/Mimi licenses and attribution are rechecked before public distribution.

This checklist is preparation guidance; no repository publication, video upload, deck submission or deployment has been performed automatically.
