# GOOGLE_SETUP.md — Free Google OAuth Setup for SmartPark Student Login

Google OAuth is completely FREE. You only need a Google account.
The free tier allows unlimited sign-ins with no credit card required.

---

## Step 1 — Go to Google Cloud Console

Open: https://console.cloud.google.com
Sign in with any Google account (your personal Gmail is fine).

---

## Step 2 — Create a New Project

1. Click the project dropdown at the top left (it shows "Select a project")
2. Click "NEW PROJECT"
3. Name it: SmartPark  (or anything you like)
4. Click "CREATE"
5. Wait ~10 seconds, then select your new project from the dropdown

---

## Step 3 — Enable the Google+ API

1. In the left sidebar, click "APIs & Services" → "Library"
2. Search for: "Google+ API"
3. Click on it → click "ENABLE"

   (Also enable "Google Identity" if shown)

---

## Step 4 — Configure the OAuth Consent Screen

1. Go to "APIs & Services" → "OAuth consent screen"
2. Choose "External" → click CREATE
3. Fill in:
   - App name: SmartPark
   - User support email: your email
   - Developer contact email: your email
4. Click "SAVE AND CONTINUE" through all steps
5. On the "Test users" page, add your Gmail address (and any student emails)
   NOTE: While in "Testing" mode, only added test users can sign in.
   To allow all users: publish the app (Publish App button on consent screen page)

---

## Step 5 — Create OAuth 2.0 Credentials

1. Go to "APIs & Services" → "Credentials"
2. Click "+ CREATE CREDENTIALS" → "OAuth 2.0 Client IDs"
3. Application type: Web application
4. Name: SmartPark Web
5. Under "Authorized redirect URIs", click "+ ADD URI" and enter:

   http://localhost:5000/google/callback

   If running on a different machine on your network, also add:
   http://YOUR_PC_IP:5000/google/callback
   e.g. http://192.168.1.5:5000/google/callback

6. Click "CREATE"
7. A popup shows your credentials — copy both values:
   - Client ID      (looks like: 123456789-abc...apps.googleusercontent.com)
   - Client Secret  (looks like: GOCSPX-abc123...)

---

## Step 6 — Paste Into app.py

Open app.py and find these two lines near the top:

    GOOGLE_CLIENT_ID     = "YOUR_GOOGLE_CLIENT_ID_HERE"
    GOOGLE_CLIENT_SECRET = "YOUR_GOOGLE_CLIENT_SECRET_HERE"

Replace them with your actual values:

    GOOGLE_CLIENT_ID     = "123456789-abc.apps.googleusercontent.com"
    GOOGLE_CLIENT_SECRET = "GOCSPX-yourSecretHere"

---

## Step 7 — Install the dependency and restart

    pip install authlib requests
    python app.py

Now visit http://localhost:5000/student-login
Click "Continue with Google" — it will ask for Google sign-in and redirect back.

---

## FAQ

Q: Is this really free?
A: Yes. Google OAuth for sign-in (OpenID Connect) is free with no usage limits.
   You do NOT need billing enabled.

Q: Can students use any Google account?
A: While the app is in "Testing" mode, only emails you added as test users can log in.
   To allow all Google accounts: go to OAuth consent screen → click "PUBLISH APP".
   Publishing is also free and instant.

Q: Students get "Access blocked: SmartPark has not completed the Google verification"?
A: Click "Advanced" → "Go to SmartPark (unsafe)" — this is normal for apps in testing mode.
   It disappears once you publish the app.

Q: What data does SmartPark access from Google?
A: Only: name, email address, and profile picture. Nothing else.
   No calendar, drive, or contacts access.

Q: Can I run this on a server so students access it over the internet?
A: Yes. Replace http://localhost:5000 with your server URL in the redirect URI.
   Make sure port 5000 is open or use a reverse proxy like nginx.

---

## Troubleshooting

| Error | Fix |
|-------|-----|
| "redirect_uri_mismatch" | The URL in Google Console must exactly match your server URL |
| "Access blocked" | Add your email to Test users, or Publish the app |
| "oauth not configured" | You left GOOGLE_CLIENT_ID as "YOUR_GOOGLE_CLIENT_ID_HERE" |
| authlib import error | Run: pip install authlib requests |
