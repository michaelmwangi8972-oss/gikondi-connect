# Group calls setup

Gikondi Connect uses LiveKit Cloud for audio and in-call chat. The site stores
the call state, issues short-lived member tokens, and enforces the 50-person
room limit. LiveKit API secrets stay on the server.

1. Create a LiveKit Cloud project and copy its WebSocket URL, API key, and API
   secret from the project settings.
2. Add these environment variables to the local `.env` file and to the
   PythonAnywhere web app environment:

   ```text
   LIVEKIT_URL=wss://your-project.livekit.cloud
   LIVEKIT_API_KEY=your-api-key
   LIVEKIT_API_SECRET=your-api-secret
   ```

3. Install the added Python package with the app's virtual environment:

   ```text
   pip install -r requirements.txt
   ```

   PythonAnywhere free accounts restrict outbound connections to an allowlist.
   If the LiveKit project host is not allowed, request that PythonAnywhere add
   the LiveKit HTTPS API host to the allowlist or use a PythonAnywhere plan
   with unrestricted outbound internet. The browser connects to LiveKit
   directly for the live audio.

4. Restart the local Flask app or reload the PythonAnywhere web app.
5. Sign in as an admin, open **Group call and chat** on the dashboard, and
   start a call. Members can join from the same page.

The first version is audio-only. Members can mute themselves. Admins can mute
everyone or an individual member, remove a member, and end the call. Call chat
is live and visible only to people currently connected to the call; messages
are not saved after the call.

Use HTTPS for deployed calls. A browser requires a secure page to grant
microphone access. LiveKit's current free allowance has usage and bandwidth
limits; check its pricing and quota pages before larger or regular calls.

