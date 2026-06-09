# Meta Ads Automation

A full-stack app to authenticate with a **Meta (Facebook) Business account**, browse its ad accounts, and upload a complete ad — campaign → ad set → creative (with image) → ad — straight to the Meta Marketing API.

- **Backend:** Python + FastAPI (async Graph/Marketing API client)
- **Frontend:** React + Vite
- **Storage:** local file-backed dev sessions (`backend/.session_store.json`) so login survives backend reloads

```
Nitin_Kansal/
├── backend/        FastAPI app + Meta API client
│   ├── app/
│   │   ├── main.py            app entrypoint + CORS
│   │   ├── config.py          .env settings
│   │   ├── store.py           in-memory session/token store
│   │   ├── meta_client.py     Graph/Marketing API wrapper
│   │   ├── models.py          request/response schemas
│   │   ├── deps.py            auth dependency
│   │   └── routers/           auth · accounts · upload
│   ├── requirements.txt
│   └── .env.example
└── frontend/       React + Vite UI
    └── src/
        ├── App.jsx
        ├── api.js
        └── components/  Login · CampaignForm
```

---

## 1. Create a Meta App (one-time)

You said you don't have an app yet — here's the full path to credentials.

1. Go to **https://developers.facebook.com/apps** and log in.
2. Click **Create App**. For "use case" pick **Other** → app type **Business** → name it (e.g. "Ads Automation"). Create the app.
3. In the left sidebar open **App settings → Basic**. Copy the **App ID** and **App Secret** — these go in your `.env`.
4. Add **Facebook Login for Business** (find it under "Add products" / "Use cases"):
   - Open its **Settings**.
   - Under **Valid OAuth Redirect URIs** add your public callback URL (see "Localhost + published app" section below), for example:
     `https://<your-ngrok-domain>.ngrok-free.app/api/auth/callback`
   - Save.
5. Add the **Marketing API** product (Add products → Marketing API).
6. Permissions used by this app: `ads_management`, `ads_read`, `business_management`, `pages_show_list`, `pages_read_engagement`.
   - While your app is in **Development mode**, these work for users with a role on the app (you, as admin, do). Add anyone else who needs to test under **App roles → Roles**.
   - To let arbitrary users log in you'd submit those permissions for **App Review** and switch the app to Live — not needed for development.
7. Make sure your Facebook user has access to at least one **Ad Account** and one **Page** in **Business Manager** (business.facebook.com), otherwise the lists will be empty.

> **Test mode tip:** new ad accounts and dev apps can create campaigns in `PAUSED` state without spending. This app defaults everything to `PAUSED` so nothing goes live by accident.

---

## 2. Configure the backend

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# edit .env and paste your META_APP_ID and META_APP_SECRET
```

`.env` keys are documented inline in the file itself.

Run it:

```bash
uvicorn app.main:app --reload --port 8000
```

API docs are then at **http://localhost:8000/docs**.

---

## 3. Run the frontend

```bash
cd frontend
npm install
npm run dev
```

Open **http://localhost:5173**. Vite proxies `/api` to the backend on `:8000`,
so the session cookie just works (same-origin).

---

## 4. Use it

1. Click **Continue with Facebook** → authorize → you're redirected back logged in.
2. Pick an **ad account** from the dropdown.
3. Fill the form (the 11 tracker fields below). Open **Advanced delivery settings**
   to set the Page, budget, targeting, optimization goal, and CTA (sensible
   defaults are pre-filled).
4. Click **Upload to ad account**. The backend downloads the image from the
   **File Drive Link**, uploads it to the account, then creates campaign → ad set
   → creative → ad and returns all four IDs. The row also appears in the
   **Recent uploads** table.
5. Review the result in **Ads Manager**; flip status to ACTIVE there when ready.

> **Google Drive links** must be shared as *"Anyone with the link."* The backend
> auto-converts `drive.google.com/file/d/<id>/...` and `?id=<id>` links into a
> direct-download URL. Plain image URLs work too.

---

## Localhost + published app (Meta App Domains restriction)

Meta does not allow `localhost` in **App Domains**. Use a public tunnel domain.

1. Start backend locally on port `8000`.
2. Start tunnel:

```bash
ngrok http 8000
```

3. Copy the HTTPS tunnel URL, e.g. `https://abcd-12-34-56-78.ngrok-free.app`.
4. Set in `backend/.env`:

```env
META_REDIRECT_URI=https://abcd-12-34-56-78.ngrok-free.app/api/auth/callback
FRONTEND_URL=http://localhost:5173
```

5. In Meta Developer Console:
   - **App Domains**: add `ngrok-free.app`
   - **Facebook Login > Settings > Valid OAuth Redirect URIs**: add the exact callback URL from step 4.
6. Restart backend.

Notes:
- This app supports OAuth callback session recovery by `state`, so login still works even if callback host differs from localhost during tunnel usage.
- If your ngrok URL changes, update `META_REDIRECT_URI` and Meta redirect URI.

---

## The form fields → Meta mapping

| Form field | Goes to Meta as | Notes |
|------------|-----------------|-------|
| **Ad Name** | campaign / ad set / ad names | |
| **Date** | — | tracking metadata only |
| **Campaign Type** | campaign `objective` | Traffic→OUTCOME_TRAFFIC, Sales→OUTCOME_SALES, etc. |
| **Product** | — | tracking metadata only |
| **Format** | creative type | `Image`, `Video`, or `Carousel` (see below) |
| **Source** | — | tracking metadata only |
| **Primary Text** | creative `message` | |
| **Headline** | creative `name` (headline) | |
| **Landing Page URL Link** | creative `link` + CTA target | |
| **File Drive Link** | downloaded → `adimages` → `image_hash` | |
| **Live Status** | effective status | Paused→PAUSED, Live→ACTIVE |

### Formats

| Format | What you provide in File Drive Link | How it's built |
|--------|--------------------------------------|----------------|
| **Image** | one image link | `adimages` → `image_hash` → `link_data` creative |
| **Video** | one video link | `advideos` → wait for processing → auto thumbnail → `video_data` creative |
| **Carousel** | 2–10 image links (one per line / comma-separated) | each → `adimages` → `child_attachments` creative |

### API call sequence

| Step | Endpoint |
|------|----------|
| Download media | from the Drive/URL link(s) |
| Image / carousel cards | `POST act_<id>/adimages` → `image_hash` |
| Video | `POST act_<id>/advideos` → poll `GET /<video_id>?fields=status` → `GET /<video_id>/thumbnails` |
| Campaign | `POST act_<id>/campaigns` |
| Ad set | `POST act_<id>/adsets` (budget in minor units, targeting) |
| Creative | `POST act_<id>/adcreatives` (object_story_spec) |
| Ad | `POST act_<id>/ads` (links ad set + creative) |

> **Video note:** Meta processes videos asynchronously. The backend polls for up
> to ~2 minutes for the video to be `ready` and then uses the auto-generated
> thumbnail. Very large/long videos may exceed that window — retry or use a
> smaller file. (Simple multipart upload is used, best for files under ~1 GB.)

Budgets are entered in major units (e.g. `10.00`) and converted to minor units
(cents) before sending. Date / Product / Format / Source are saved with each
upload and shown in the **Recent uploads** table (in-memory, cleared on restart).

## Notes & limitations

- **Dev session persistence:** tokens/sessions are saved to `backend/.session_store.json`.
  Delete that file or use logout to clear local auth state.
- **Formats:** Image, Video, and Carousel are supported. One ad per upload.
  Dynamic/Instagram-only placements aren't wired up but the client is easy to extend.
- **Video upload** uses simple (non-resumable) multipart, best for files under
  ~1 GB; processing is polled for up to ~2 minutes.
- The OAuth `state` parameter is validated to prevent CSRF.
