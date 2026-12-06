// Cloudflare Worker: starts the kalshi_data "daily" GitHub Actions workflow on time.
// GitHub's own `schedule:` trigger often runs late or skips; Cloudflare cron triggers fire on time.
// (Same pattern as investr_data/factor_db/cloudflare/dispatch_worker.js.)
//
// Setup (Cloudflare dashboard -> Workers & Pages -> Create -> "Hello World" worker):
//   1. Paste this file as the worker code and deploy.
//   2. Settings -> Variables and Secrets: add secret GITHUB_TOKEN = a fine-grained GitHub token
//      limited to VLiu314/kalshi_data, with "Actions: Read and write" permission.
//   3. Settings -> Triggers -> Cron Triggers: add "47 10 * * *" (UTC).
// Optional variables: REPO (default VLiu314/kalshi_data), WORKFLOW (default daily.yml), REF (default main).
// The workflow skips if today's snapshot is already in R2, so the GitHub cron can stay as a backup.
export default {
  async scheduled(event, env, ctx) {
    ctx.waitUntil(dispatch(env));
  },
  // The public URL does nothing (so nobody can trigger runs); test with "Trigger scheduled event"
  // in the dashboard, then check the Actions tab for a workflow_dispatch run.
  async fetch() {
    return new Response("kalshi_data dispatcher: runs on its cron trigger only\n");
  },
};

async function dispatch(env) {
  const repo = env.REPO || "VLiu314/kalshi_data";
  const workflow = env.WORKFLOW || "daily.yml";
  const ref = env.REF || "main";
  const r = await fetch(`https://api.github.com/repos/${repo}/actions/workflows/${workflow}/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_TOKEN}`,
      Accept: "application/vnd.github+json",
      "User-Agent": "kalshi-data-dispatch",
      "X-GitHub-Api-Version": "2022-11-28",
    },
    body: JSON.stringify({ ref }),
  });
  if (r.status !== 204) {
    throw new Error(`dispatch failed: ${r.status} ${await r.text()}`);
  }
}
