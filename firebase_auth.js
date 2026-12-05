/**
 * firebase_auth.js
 * Generates a short-lived Google OAuth2 access token from a service-account key file.
 * No Firebase SDK required — just the standard fetch API.
 */

import fs from "fs";
import crypto from "crypto";

const KEY_PATH = process.env.FIREBASE_KEY_PATH || "firebase_key.json";
const SCOPES = "https://www.googleapis.com/auth/firebase.database https://www.googleapis.com/auth/userinfo.email";

let _token = null;
let _tokenExpiry = 0;

function loadKey() {
  // Support raw JSON string in env var (for Render/cloud deploys where the file isn't present)
  const raw = process.env.FIREBASE_KEY_JSON;
  if (raw) return JSON.parse(raw);
  return JSON.parse(fs.readFileSync(KEY_PATH, "utf8"));
}

function base64url(buf) {
  return buf.toString("base64").replace(/\+/g, "-").replace(/\//g, "_").replace(/=/g, "");
}

function makeJWT(key) {
  const now = Math.floor(Date.now() / 1000);
  const header = base64url(Buffer.from(JSON.stringify({ alg: "RS256", typ: "JWT" })));
  const claim = base64url(
    Buffer.from(
      JSON.stringify({
        iss: key.client_email,
        sub: key.client_email,
        aud: "https://oauth2.googleapis.com/token",
        iat: now,
        exp: now + 3600,
        scope: SCOPES,
      })
    )
  );
  const unsigned = `${header}.${claim}`;
  const sign = crypto.createSign("RSA-SHA256");
  sign.update(unsigned);
  const sig = base64url(sign.sign(key.private_key));
  return `${unsigned}.${sig}`;
}

export async function getFirebaseToken() {
  if (_token && Date.now() < _tokenExpiry) return _token;

  const key = loadKey();
  const jwt = makeJWT(key);

  const res = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "urn:ietf:params:oauth:grant-type:jwt-bearer",
      assertion: jwt,
    }),
  });

  const data = await res.json();
  if (!data.access_token) throw new Error("Failed to get Firebase token: " + JSON.stringify(data));

  _token = data.access_token;
  _tokenExpiry = Date.now() + (data.expires_in - 60) * 1000;
  return _token;
}
