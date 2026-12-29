# AuraAI: Windows free-start setup guide

## Important reality check

You asked for all features with no cost. That cannot be guaranteed. This guide is a **free-to-start** plan, not a promise of unlimited free usage.

- Free AI routes can rate-limit or run out of quota.
- True real-time voice providers have plan limits and may charge for heavier use.
- Free hosting can sleep or have limited memory/storage.
- Public Google/plugin sign-in can have verification and user quotas.
- An Android APK is free to build and share privately, but Android requires caution when installing apps from unknown sources.

Hosting, backups and the Android wrapper have their own runbooks:
[`deploy/README.md`](deploy/README.md) and
[`deploy/android/README.md`](deploy/android/README.md).

**blitz.cloud Free is suitable only for testing this app, not reliable real-time sharing.** Its free app sleeps after 30 minutes without a browser visit, and API calls/webhooks do not wake it. Keeping an app awake is a paid feature. Do not purchase anything yet. [blitz.cloud hosting information](https://blitz.cloud/hosting-for-developers/) and [pricing/FAQ](https://blitz.cloud/faq/).

No deployment, provider account, or APK build has been performed by the assistant.

## Step 1: Install the Windows tools

1. Install **Python 3.12 or newer** from https://www.python.org/downloads/.
   - During installation, tick **Add Python to PATH**.
2. Install **Git for Windows** from https://git-scm.com/download/win. You will need Git later to put the project on GitHub.
3. Do not install Android Studio yet. You will need it in the APK stage.

## Step 2: Get the project

1. Download `auraai-project.zip` from this chat/workspace.
2. Extract it to a folder such as:

   ```text
   C:\AuraAI\ai-agent-app
   ```

3. Open that folder in **PowerShell**.
4. Do not share `.env`, `backend/data`, API keys, or chat history.

## Step 3: Run AuraAI locally on Windows

Run these commands one at a time in PowerShell:

```powershell
cd C:\AuraAI\ai-agent-app
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\uvicorn.exe app.main:app --app-dir backend --env-file .env --host 127.0.0.1 --port 8000
```

If Windows says `py` is not recognized, use `python` instead of `py` in the second command. If `.env` already exists, do not overwrite it.

Keep the terminal open and open this address in Chrome or Edge:

```text
http://localhost:8000
```

Click **Explore the demo** to inspect the interface. Press **Ctrl+C** in the terminal to stop the server later.

## Step 4: Test real AI routes

1. Open **Settings → Agents & models**.
2. Press **Test** beside Free.ai, Kilo, Pollinations, LLM7, or OVH.
3. A successful test must show a real provider response. A rate-limit or quota error is a real result; do not hide it with a simulated response.
4. If you create a Groq or OpenRouter account later, put its key in the server's `.env`. Never put that key in the APK or share it in chat.

## Step 5: Choose hosting honestly

### For a quick test only: blitz.cloud Free

1. Create an account at https://dashboard.blitz.cloud and confirm your email.
2. Claim a free address and connect a GitHub repository that does **not** contain `.env` or `backend/data`.
3. Choose **Host something new → My own code/GitHub**, select the repository, and put the app online.
4. Test the public page in a browser.

Remember: the free app sleeps after 30 quiet minutes, and API calls do not wake it. It is not a reliable backend for a real-time Android call. [blitz.cloud deployment guide](https://blitz.cloud/guides/host-a-web-app/).

### For always-on sharing without paying

Investigate **Oracle Cloud Always Free** next. It can provide free compute and persistent storage, but you must use the tenancy's home region, free capacity may be unavailable, and most users need phone/card verification. The card is not charged unless you upgrade. [Oracle Free Tier](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier.htm) and [Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm).

The project includes Oracle deployment templates, but they have not been executed. Public deployment needs your specific confirmation and real DNS/HTTPS configuration.

## Step 6: Add real-time voice later

1. Create an ElevenLabs account and a real-time agent.
2. Keep `ELEVENLABS_API_KEY` and `ELEVENLABS_AGENT_ID` on the server, not in the app bundle.
3. Check current free real-time availability and quotas before promising service to friends. [ElevenLabs realtime models](https://elevenlabs.io/docs/overview/capabilities/eleven-realtime).
4. The assistant still needs to prepare the real-time token endpoint and audio-session interface. The current **Call me** flow is not that integration.
5. Test on a physical Android phone. Mocked browser tests are not a phone test.

## Step 7: Build the Android APK on Windows

1. Install **Node.js 24 or newer** and **Android Studio** with its Android SDK. Current Capacitor documentation lists these requirements. [Capacitor setup](https://capacitorjs.com/docs/getting-started/environment-setup).
2. Prepare a Capacitor wrapper around the existing web app and sync its web assets.
3. Build and sign a **release APK** in Android Studio. Android requires release apps to be signed. [Android release guidance](https://developer.android.com/studio/publish/preparing).
4. Test the APK on your own Android phone first.
5. Share only the signed APK/download link and a separate guest invite code. Do not share your database, API keys, or connected-account credentials.
6. Recipients must allow **Install unknown apps → Allow from this source** once if Android asks. Only do this for a trusted file. [Android publishing guidance](https://developer.android.com/studio/publish).

An APK works on Android, not iPhone. iPhone users need a separate browser/PWA version.

## Step 8: Add Google/plugins gradually

1. Create a Google Cloud project and an OAuth client for sign-in.
2. Add the exact HTTPS callback URLs supplied by the deployed app.
3. Let each friend authorize their own Google account; do not use your Gmail login for them.
4. Add one plugin at a time and test it. Public verification and API/user quotas can apply.

## What to do now

Start with **Steps 1–4**. Open `http://localhost:8000` and tell me whether it loaded. If it did not, send the exact error message from PowerShell or the browser—never send passwords or API keys. After that, we can prepare the GitHub/deployment files and the real-time Android integration in small, testable steps.
