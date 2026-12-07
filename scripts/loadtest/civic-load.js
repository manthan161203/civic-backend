// k6 load test for the /api/v1 citizen paths: reads, issue reports and photo uploads.
//
// Each virtual user is one citizen from tokens.json (scripts/loadtest/seed_users.py), so rate
// limits count per user as they do in production. A user reads the issue list, the nearby map,
// their profile and the public leaderboard, pauses like a person would, and now and then files a
// report (WRITE_SHARE) and adds a photo to it (PHOTO_SHARE).
//
// Targets (docs/PRODUCTION-READINESS.md, P5): read p95 under 300 ms, write p95 under 600 ms,
// photo upload p95 under 2 s, failed requests under 0.5%. A missed target fails the run.
//
// Settings, all through -e NAME=value:
//   BASE_URL     the API, e.g. http://host.docker.internal:8100 (required)
//   TOKENS_FILE  path of the seeded tokens, relative to this script (default .tokens.json)
//   VUS          concurrent users at the plateau (default 20)
//   RAMP         time to reach VUS (default 30s); HOLD how long to stay there (default 1m)
//   WRITE_SHARE  share of iterations that report an issue (default 0.1)
//   PHOTO_SHARE  share of reports that get a photo (default 0.5)
//   REPORTS_PER_USER  most reports one user files in a run (default 8; the API allows 10 a day)
//   PHOTO_FILE   a real photo to upload instead of the 1x1 PNG, relative to this script

import { check, sleep } from "k6";
import encoding from "k6/encoding";
import http from "k6/http";
import { SharedArray } from "k6/data";

const BASE_URL = __ENV.BASE_URL;
if (!BASE_URL) {
  throw new Error("Set BASE_URL, e.g. -e BASE_URL=http://host.docker.internal:8100");
}
const API = `${BASE_URL.replace(/\/$/, "")}/api/v1`;
const VUS = Number(__ENV.VUS || 20);
const WRITE_SHARE = Number(__ENV.WRITE_SHARE || 0.1);
const PHOTO_SHARE = Number(__ENV.PHOTO_SHARE || 0.5);
const REPORTS_PER_USER = Number(__ENV.REPORTS_PER_USER || 8);
const ISSUE_TYPES = ["garbage", "pothole", "streetlight", "drain", "water"];
// About 3 km around the ward centre, so reports are not all duplicates of each other.
const SPREAD_DEGREES = 0.03;
const ONE_PIXEL_PNG =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";

const seeded = JSON.parse(open(__ENV.TOKENS_FILE || ".tokens.json"));
const tokens = new SharedArray("tokens", () => seeded.tokens);
const photo = __ENV.PHOTO_FILE
  ? open(__ENV.PHOTO_FILE, "b")
  : encoding.b64decode(ONE_PIXEL_PNG);
const photoName = __ENV.PHOTO_FILE ? __ENV.PHOTO_FILE.split("/").pop() : "pixel.png";
// Module state is per virtual user in k6.
let reportsFiled = 0;
const photoType = photoName.toLowerCase().endsWith(".png") ? "image/png" : "image/jpeg";

export const options = {
  scenarios: {
    citizens: {
      executor: "ramping-vus",
      startVUs: 0,
      stages: [
        { duration: __ENV.RAMP || "30s", target: VUS },
        { duration: __ENV.HOLD || "1m", target: VUS },
        { duration: "10s", target: 0 },
      ],
      gracefulRampDown: "10s",
    },
  },
  thresholds: {
    "http_req_duration{kind:read}": ["p(95)<300"],
    "http_req_duration{kind:write}": ["p(95)<600"],
    "http_req_duration{kind:photo}": ["p(95)<2000"],
    http_req_failed: ["rate<0.005"],
    checks: ["rate>0.995"],
  },
};

function headers(token) {
  return { Authorization: `Bearer ${token}` };
}

function nearCentre(value) {
  return value + (Math.random() - 0.5) * 2 * SPREAD_DEGREES;
}

function pause() {
  sleep(1 + Math.random() * 2);
}

function read(token, path, name) {
  const response = http.get(`${API}${path}`, {
    headers: headers(token),
    tags: { kind: "read", name },
  });
  check(response, { [`${name} 200`]: (r) => r.status === 200 });
}

function reportIssue(token) {
  const body = {
    issue_type: ISSUE_TYPES[Math.floor(Math.random() * ISSUE_TYPES.length)],
    description: `Load test report ${__VU}-${__ITER}`,
    latitude: nearCentre(seeded.latitude),
    longitude: nearCentre(seeded.longitude),
    ward_id: seeded.ward_id,
  };
  const response = http.post(`${API}/issues`, JSON.stringify(body), {
    headers: { ...headers(token), "Content-Type": "application/json" },
    tags: { kind: "write", name: "report issue" },
  });
  check(response, { "report issue 201": (r) => r.status === 201 });
  return response.status === 201 ? response.json("data.id") : null;
}

function addPhoto(token, issueId) {
  const response = http.post(
    `${API}/issues/${issueId}/photos?photo_type=before`,
    { photos: http.file(photo, photoName, photoType) },
    { headers: headers(token), tags: { kind: "photo", name: "add photo" } },
  );
  check(response, { "add photo 200": (r) => r.status === 200 });
}

export default function () {
  const token = tokens[(__VU - 1) % tokens.length];
  const nearby = `latitude=${seeded.latitude}&longitude=${seeded.longitude}&radius_km=3`;

  read(token, "/issues?page=1&size=20", "list issues");
  pause();
  read(token, `/issues/nearby?${nearby}`, "nearby issues");
  pause();
  read(token, "/me", "profile");
  pause();
  read(token, "/public/leaderboard", "leaderboard");
  pause();

  if (reportsFiled < REPORTS_PER_USER && Math.random() < WRITE_SHARE) {
    reportsFiled += 1;
    const issueId = reportIssue(token);
    pause();
    if (issueId && Math.random() < PHOTO_SHARE) {
      addPhoto(token, issueId);
      pause();
    }
  }
}
