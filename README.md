# FormSaathi

**Ab Forms bhi bol sakenge**

FormSaathi is an independent civic-assistance prototype that turns reviewed form content into a focused, voice-guided preparation workflow. Department employees can upload, extract, edit, review and publish forms. Citizens can use text inserted by Wispr Flow to ask grounded questions, fill one field at a time, confirm safe readbacks, prepare a printable summary, and raise FormSaathi support complaints.

FormSaathi is **not an official government portal**. It does not submit applications, make eligibility decisions, fill an official source PDF, or send official grievances.

## Start with no API keys

Only Docker is required. Do not create an `.env` file for the no-key demo.

```bash
docker compose up
```

Open <http://localhost:8000>. `docker compose up --build` is also supported.

The app starts independently of Maya and the optional LLM. On the employee login screen, choose **Enter as demo official**. Citizen access asks only for a nickname and language. No shared demo password is shipped.

On first start:

- `app` initializes SQLite, persists a generated signing secret, and seeds two clearly labeled self-authored practice forms.
- `tts` starts its health API immediately, then downloads the pinned Maya files and performs a warm-up in the background. The app does not wait for it.
- The Maya download is approximately 2.73 GB (1.89 GB backbone plus 838 MB decoder) at the current pinned snapshot. The named `maya_models` volume avoids repeat downloads.
- Until Maya is ready, all guidance remains visible and retryable. There is no alternate voice provider.
- Without an LLM key, the interface shows: “AI API key needed — add your key to enable AI assistance.” Upload fallback, manual review, forms, drafts, deterministic sample guidance, complaints, notifications and printing still work.

Stop with `Ctrl+C`. Data persists in the named volumes. To inspect state:

```bash
docker compose ps
docker compose logs app
docker compose logs tts
curl http://localhost:8000/health
```

## Optional configuration

Copy `.env.example` to `.env` only when you need optional integrations or configured employee access.

```env
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_API_KEY=your-key
LLM_MODEL=provider-documented-model-id
```

Groq’s OpenAI-compatible base URL is shown as an example; NVIDIA’s documented compatible base URL can be configured as `https://integrate.api.nvidia.com/v1`. FormSaathi never invents a model ID: set `LLM_MODEL` to a model currently documented by the chosen provider. Keys are used by the backend only.

For a non-demo employee, set both `EMPLOYEE_USERNAME` and `EMPLOYEE_PASSWORD`. The password is stored as a salted PBKDF2-SHA256 verifier. Set a strong `APP_SECRET` for any non-local deployment; when omitted locally, a random secret is generated once and persisted in `app_data`.

## Wispr Flow: actual role in FormSaathi

Wispr Flow is an external dictation app. FormSaathi does not integrate a Wispr API, capture microphone audio, use `MediaRecorder`, call browser speech recognition, detect recording, or know whether Wispr is active. Flow inserts text into the currently focused FormSaathi text area; the citizen reviews it and explicitly presses Send or Save.

Verified against the [official first-dictation guide](https://docs.wisprflow.ai/articles/6409258247-starting-your-first-dictation) and [official system requirements](https://docs.wisprflow.ai/articles/1036674442-Supported-devices-and-system-requirements):

- Windows 10/11: focus the field, hold the configured shortcut (default `Ctrl + Win`), speak, then release.
- macOS 12+: the default is `Fn` on an Apple keyboard; configured shortcuts can differ.
- iPhone: iOS 18.3+ uses the Flow keyboard and requires Full Access, sign-in and microphone permission.
- Android: Android 13+ uses the Flow Bubble and needs microphone, overlay and accessibility permissions.
- Linux, Chromebooks, iPad and remote/virtual desktop use are not officially supported. Typed input remains the accessibility fallback.
- Flow is external and may process dictation according to its own policies. Always review inserted text, especially personal data. Sensitive identifiers in FormSaathi are marked for private typed entry.

## Maya 2 Native integration

The `tts` service is a one-worker internal HTTP wrapper around the CPU `llama-tts` command documented by [RayCodes_Maya2-Native](https://github.com/47thtechcorner/RayCodes_Maya2-Native). It exposes `/health` and `/synthesize`, uses `-ngl 0`, accepts only `hi` and `en` in this prototype, has a bounded timeout, and deletes per-request temporary audio.

Pinned components:

- Model: `Harsha001/Maya2-Native-GGUF`, snapshot `afbf9e5`, files `Maya2-Native-Q8_0_ROCMFPX.gguf` and `mmproj-Maya2-Native-Q8_0.gguf`.
- Runtime: `HarshaVardhan3002/ROCmFPX`, commit `8a705e2f7`, CPU build of `llama-tts`.
- Voice: `Vaidehi` by default; configurable through `TTS_VOICE` without changing provider.

Upstream review found a material mismatch: the RayCodes README currently names the older `Maya2-Native-Q4_K_M.gguf`, while the verified model snapshot removed the stock-format files and publishes ROCmFPX variants. The wrapper follows the same documented command interface but uses the current Q8 ROCmFPX file. The RayCodes repository did not expose a license file during review, so its Python source is not copied or redistributed here. The Maya model is Apache-2.0, ROCmFPX/llama.cpp is MIT, and Mimi attribution remains CC-BY-4.0. Review all upstream notices before redistribution.

### Performance measurement

The wrapper runs one short Hindi warm-up after model acquisition and writes measured values to `/models/last_benchmark.json`: CPU compute seconds, WAV duration, real-time factor, cache status and configured hardware note. It also exposes the result in `tts:/health`.

No Maya latency or resource figure is claimed from this build session: the available Windows host denied access to the Docker WSL engine, so the model could not be downloaded or measured here. Do not substitute upstream GPU figures for local CPU results. After first readiness, obtain the actual measurement with:

```bash
docker compose exec tts python -c "import json; print(json.load(open('/models/last_benchmark.json')))"
docker stats --no-stream
```

Expect first start to require the model download, compilation during image build, several gigabytes of disk, and significant CPU/RAM during synthesis. Exact RAM, cold latency and warm latency are host-dependent and must be recorded from the commands above.

## Product workflows

### Employee

- Signed, server-enforced employee session; configured login or explicitly labeled local demo access.
- Department-scoped dashboard metrics calculated from SQLite: forms, rolling seven-day citizen preparations, open inquiries, complaint counts and resolution breakdown.
- Form list/search/filter/archive; published versions are immutable and archive does not break existing citizen drafts.
- PDF, JPG, PNG and DOCX upload with magic-byte validation, size/page limits, safe local names, PDF/DOCX text extraction and English/Hindi image OCR.
- One structured review screen with source preview, editable ordered fields, bilingual explanations, source provenance, review flags and explicit publish confirmation.
- No-key heuristic extraction creates a review draft. Configured LLM extraction is validated with Pydantic and still requires human review.
- Publishing records reviewer/date/version, creates a notification, and queues Hindi/English Maya guidance without blocking the request.
- Complaint queue/detail with claim, clarification, internal note, citizen response, documented resolution and reopen.
- Notification center with database unread counts and department-scoped links.

### Citizen

- Anonymous signed session using only nickname and Hindi/English preference; no mandatory phone, Aadhaar or password.
- Published-form search, reviewed overview and immutable version-pinned fill draft.
- One-field-at-a-time responsive workflow with field progress, provenance, Wispr focus controls and editable transcripts.
- Deterministic commands/intents, reviewed sample explanations/examples/where-to-find answers, and tightly grounded optional LLM Q&A.
- Local type/date/choice validation; pending answer followed by explicit confirmation; sensitive values use masked readback and no shared TTS cache.
- Resume, required-field enforcement, completion idempotence, printable preparation summary and delete-draft control through the API.
- Own complaints only, with history, employee response, explicit low-risk automatic-resolution confirmation and reopen.
- Citizen notifications for complaint status/response changes.

### Complaint safeguards

Automatic resolution is limited to reviewed, source-grounded field guidance for low-risk form-confusion/technical tickets, and only after the citizen explicitly confirms it solved the issue. Eligibility disputes, legal matters, suspected fraud and missing/contradictory official information cannot auto-resolve. Employee resolution requires a note. Every state change is recorded in `complaint_events` and relevant audit events.

## Architecture

```text
Browser (vanilla HTML/CSS/ES modules)
  ├─ Wispr Flow inserts text into focused fields (external app)
  └─ FastAPI :8000
       ├─ signed cookie sessions + CSRF + rate limits
       ├─ SQLite migrations, scoped records and audit events
       ├─ local uploads + PDF/DOCX/OCR extraction
       ├─ one OpenAI-compatible adapter (optional hosted LLM)
       └─ internal HTTP → Maya wrapper :8001
                            ├─ one bounded CPU synthesis worker
                            └─ pinned GGUF files in maya_models
```

Application data is local in `app_data`, `uploads` and `audio_cache`. Wispr Flow and the configured LLM are external services. Personalized readback bypasses the shared cache; the app never stores microphone audio because it never receives audio.

## Security notes

- Backend authorization protects every employee, citizen, notification, complaint, draft and source-file route; hiding a menu is never the authorization boundary.
- Citizen records are owner-scoped; employee records are department-scoped.
- Cookie sessions are signed, `HttpOnly` and `SameSite=Lax`; set `SECURE_COOKIES=true` behind HTTPS. State changes require a session CSRF token.
- Queries are parameterized, SQLite foreign keys are enabled, migrations/seeding are idempotent, and published form versions are immutable.
- Uploads are treated as untrusted: allowed magic bytes, 15 MB cap, 25-page PDF cap, generated names and controlled storage roots. Extracted text and citizen messages are delimited as untrusted model input.
- The LLM has no web/tool access. Output schemas and source references are checked. Only one retry is used for retryable transport/provider failures.
- No production secrets, citizen data, official emblems, or official government forms are included.

For production, add TLS, a server-side session store, durable worker supervision, stronger distributed rate limiting, malware scanning, backup/retention policy, multi-department provisioning and a formal privacy/security review.

## Tests

The pytest suite covers fallback extraction, schema/domain validation, prompt-injection routing, command intent, sensitive readback masking, cache keys, seed idempotence, CSRF/role enforcement, cross-citizen isolation, no-key behavior, TTS failure recovery, upload/review/publish, draft completion idempotence, complaint resolution safeguards and notifications.

```bash
docker compose --profile test run --rm --build test
```

The dedicated test stage installs `requirements-dev.txt`; the production image contains only runtime dependencies. The source also supports:

```bash
python -m venv .venv
. .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
pytest -q
```

Manual browser checks should cover `/`, both dashboards, a narrow mobile viewport, keyboard-only focus, upload/review/publish, the two separate dictation text areas, notification counts and print preview. Live Wispr and Maya verification require a supported host, microphone, Flow account, completed model download and user gesture for audio playback.

## Seed data

`assets/` contains two generated self-authored PDFs and adjacent JSON labels: a pension-assistance practice form and a ration-card-update practice form. They are prominently marked practice examples, contain no real personal data, and intentionally state no official eligibility, fees, deadlines or submission route. `scripts/generate_sample_pdfs.py` reproducibly rebuilds them.

## API surface

Interactive API documentation is at `/api/docs` in the local prototype. Routes cover health/status/session, employee dashboard/forms/review/publish/archive, citizen listing/fill/question/confirm/review/complete, both complaint views, notifications and TTS synthesis.

See [DEMO.md](DEMO.md) for a three-minute demo path and submission checklist.
