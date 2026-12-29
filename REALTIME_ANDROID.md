# AuraAI real-time voice + Android APK guide

## Status

For the wrapper itself see [`deploy/android/README.md`](deploy/android/README.md),
which reviews Trusted Web Activity versus Capacitor and lists the server-side changes
made for it (icons, manifest, `/.well-known/assetlinks.json`). For hosting and
backups see [`deploy/README.md`](deploy/README.md).

This is a planning guide only. No real-time voice provider account, public deployment, or APK has been created. The current **Call me** button opens an in-app call screen and then starts browser speech recognition and speech synthesis. It is turn-based, not a continuous two-way audio call.

## Recommended architecture

1. Keep AuraAI's FastAPI backend and existing chat/plugins.
2. Host the backend at a public **HTTPS** address. Microphone access and real-time audio connections need a secure, reachable service.
3. Connect **Call me** to a real-time speech-to-speech provider. ElevenLabs is a practical option because its official JavaScript SDK supports voice conversations over WebRTC or WebSocket, and private agents can use server-created tokens or signed URLs. [Official JavaScript SDK](https://elevenlabs.io/docs/conversational-ai/libraries/java-script) and [WebSocket guide](https://elevenlabs.io/docs/conversational-ai/libraries/web-sockets).
4. Wrap the existing web app with **Capacitor** to produce an Android APK. Capacitor uses Android Studio/Android SDK for the native build. [Capacitor setup](https://capacitorjs.com/docs/getting-started/environment-setup) and [build workflow](https://capacitorjs.com/docs/basics/workflow).

ElevenLabs offers a free account/tier, but real-time agent usage, concurrent sessions, and model availability depend on the current plan and quotas. Check the account limits before promising free usage to friends and family. [Billing information](https://elevenlabs.io/docs/overview/administration/billing).

## What you need to provide

1. Create an ElevenLabs account and a real-time voice agent. Keep the API key and agent ID private. Add them to the server's `.env` as `ELEVENLABS_API_KEY` and `ELEVENLABS_AGENT_ID`; do not paste the secret key into chat or into the APK.
2. Choose public HTTPS hosting. The included Oracle Always Free templates are a possible option, but deployment has not been tested or performed. Set `PUBLIC_BASE_URL` to the real HTTPS address and disable demo login for a public guest app.
3. Build the Android APK on a computer with Android Studio and the Android SDK. The current preparation sandbox has Java and Node.js but no Android SDK; its Node.js version is older than the current Capacitor setup documentation recommends. Therefore, no tested APK is being claimed here.
4. Test the real-time call on a physical Android phone with a microphone and a reliable internet connection. Browser or sandbox mocks are not a physical-device test.

## What you can share personally

Share only:

- a trusted download link for the signed APK, or the APK file through a channel you trust;
- a separate guest invite/access code;
- short instructions for installation and microphone permission.

Do **not** share your `.env`, API keys, SQLite database, chat history, Gmail/plugin credentials, or private profiles. For family and friends, use a separate guest/voice-only profile or app instance so they cannot see your conversations or connected apps.

Do not enable public demo login or expose your administrator account. Real users should have their own invite or sign-in.

## Minimum steps for an Android recipient

1. Open the trusted APK download link on their Android phone.
2. If Android asks, choose **Install unknown apps → Allow from this source** once. Only do this for a file you trust. Android requires this opt-in for installations outside a first-party app store. [Android publishing guidance](https://developer.android.com/studio/publish).
3. Install and open **AuraAI**.
4. Allow microphone access, then tap **Call** and speak naturally.

An APK is Android-only. iPhone users cannot install an Android APK; they need a separate browser/PWA version of the same hosted app.

## Security notes

- Keep the real-time provider API key on the server. The browser receives only a short-lived token or signed URL.
- Add authentication, rate limiting, and abuse controls before sharing publicly.
- Use HTTPS and a strong `SECRET_KEY`.
- Turn off **Install unknown apps** after installation if you want to reduce future sideloading risk.
- Test with a small group first, then share the link individually.

## Next implementation step

The next safe step is to prepare the real-time backend endpoint and Capacitor Android project source, without deploying anything or asking for your API key. A physical phone test and your provider/hosting choices are still required.
