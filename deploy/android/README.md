# Android wrapper: review and build path

**Status: no APK exists, and no Android project is in this repository.** What is in
the repository is everything the wrapper needs from the server side, plus this
review of the two realistic options.

Reviewed on 2026-12-29 against the web app in this repository. Android tooling was
not available in the preparation environment, so nothing here is a device test.

## The two options, and why the recommendation is TWA

| | Trusted Web Activity (TWA) | Capacitor / WebView shell |
| --- | --- | --- |
| What runs the app | Real Chrome, full web platform | Android WebView (a stripped Chromium) |
| Web Speech recognition (`en-IN` voice input) | Works as in Chrome | **Not available**: `SpeechRecognition` is not implemented in Android WebView, so the microphone flow needs a native plugin |
| Google sign-in | Works: it is a real browser | Google blocks OAuth in embedded WebViews (`disallowed_useragent`), so sign-in needs Custom Tabs or an App Links handoff |
| Microphone prompt | Chrome's normal permission flow | Needs `RECORD_AUDIO` plus a runtime grant from `onPermissionRequest` in `WebChromeClient` |
| Service worker / offline shell | Works | Works, with different caching behaviour |
| Extra native code | None — Bubblewrap generates the project | A maintained native project, plugins and upgrades |
| Effort | Half a day, mostly signing and verification | Days, and the voice path still needs a plugin |
| Distribution | Sideload, or Play Store | Sideload, or Play Store |

AuraAI's voice input, Google sign-in and offline shell are all web features that
depend on a real browser engine, so **TWA is the better fit**. Capacitor only makes
sense if you later want native push, background audio or a native speech plugin, and
you are willing to own the extra code.

## What was missing, and what changed

| Finding | Severity | Status |
| --- | --- | --- |
| No PNG icons — Android install prompts and the TWA splash screen need them | Blocker | Fixed: `/icon-192.png`, `/icon-512.png` added, referenced in the manifest, cached by the service worker, used as `apple-touch-icon` |
| Manifest had no `id`, `scope`, `display_override` or `lang` | Needed for a stable TWA identity | Fixed in `frontend/manifest.webmanifest` |
| No `/.well-known/assetlinks.json` endpoint | Blocker: without it a TWA opens with a browser address bar | Fixed: served from `ANDROID_PACKAGE_NAME` + `ANDROID_SHA256_CERT_FINGERPRINT`, or a complete `ANDROID_ASSETLINKS_JSON` |
| No guidance for keeping secrets out of the APK | Security | Documented below; the APK is a public file |
| In-app calls are foreground-only | Design limit | Documented below; no background or PSTN calling exists |
| No native project, signing key or build | Expected | This guide replaces it; the build must happen on your machine |

## Build a TWA in eight steps

You need Node.js 18+, JDK 17 and the Android SDK command-line tools on a machine
that can install them. Bubblewrap asks for the SDK location on first run.

1. **Make the web app reachable over HTTPS.** A TWA cannot use plain HTTP. Use one
   of the hosts in [`../README.md`](../README.md).
2. **Choose a package name** that you will keep forever, for example
   `app.auraai.personal`.
3. **Initialise the project** from the live manifest:

   ```sh
   npx @bubblewrap/cli init --manifest https://YOUR-HOST/manifest.webmanifest
   ```

   Use the package name from step 2 when asked.
4. **Create and keep a signing key** (back it up; losing it means you cannot update
   the app you already shared):

   ```sh
   keytool -genkeypair -v -keystore android.keystore -alias android \
     -keyalg RSA -keysize 2048 -validity 10000
   ```

5. **Read the SHA-256 fingerprint** of that key:

   ```sh
   keytool -list -v -keystore android.keystore -alias android
   ```

   Copy the `SHA256:` line (colon-separated, upper case).
6. **Publish it from the server.** Set these on the host and restart:

   ```dotenv
   ANDROID_PACKAGE_NAME=app.auraai.personal
   ANDROID_SHA256_CERT_FINGERPRINT=AA:BB:CC:…:FF
   ```

   Then check that `https://YOUR-HOST/.well-known/assetlinks.json` returns JSON with
   your package and fingerprint — no redirect, path exactly as written. If you use
   Play Store app signing later, add the second fingerprint too (comma separated),
   or set the complete document in `ANDROID_ASSETLINKS_JSON`.
7. **Build and install:**

   ```sh
   npx @bubblewrap/cli build
   npx @bubblewrap/cli install
   ```

   Verify the APK opens without an address bar. If a bar appears, the asset links
   are wrong — that is the standard symptom.
8. **Sideload for family and friends**, or publish. An APK outside the Play Store
   needs the recipient to allow **Install unknown apps → Allow from this source**
   once. Say so in your instructions, and tell them it is Android-only: iPhone users
   need the browser/PWA version.

## Capacitor: what it would additionally require

Only if you decide you need a native shell:

1. `npm init @capacitor/app`, add the Android platform, and point
   `server.url`/web assets at the deployed app.
2. Add a speech-recognition plugin (for example a community `@capacitor-community`
   or `@capacitor-mlkit` speech plugin) and wire it into `frontend/app.js` as an
   alternative to `SpeechRecognition`.
3. Grant microphone access explicitly: `RECORD_AUDIO` in the manifest plus a runtime
   grant in `onPermissionRequest`; the browser prompt alone is not enough.
4. Handle Google sign-in outside the WebView: open the flow in Custom Tabs and
   return through an App Link, or the browser will refuse it.
5. Keep every secret out of the bundle — the app talks to the server, and the server
   holds the keys. Never ship a provider key or `SECRET_KEY` in the APK.
6. Test voice end-to-end on a real phone. An emulator without a microphone and a
   desktop browser are not tests.

## Limits that stay true in any wrapper

- **Voice** is turn-based in-app speech, not a continuous real-time audio call. See
  [`../../REALTIME_ANDROID.md`](../../REALTIME_ANDROID.md) for what a real-time
  provider would need.
- **In-app calls** ring only while the app is open; there is no background, push or
  telephone-number calling.
- **Sign-in** needs real Google OAuth credentials configured on the host, with that
  host's callback URLs registered.
- **Data** lives in each host's own SQLite file, so the wrapper sees whatever the
  host it points at has, and nothing from another host.
- **No APK is included in this repository**, and no build has been verified.
