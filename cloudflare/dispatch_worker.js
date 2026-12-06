// Cloudflare Worker: starts the kalshi_data GitHub Actions workflows on time.
// GitHub's own `schedule:` trigger often runs late or skips; Cloudflare cron triggers fire on time.
// (Same pattern as investr_data/factor_db/cloudflare/dispatch_worker.js.)
//
// Setup (Cloudflare dashboard -> Workers & Pages -> Create -> "Hello World" worker):
//   1. Paste this file as the worker code and deploy.
//   2. Settings -> Variables and Secrets: add secret GITHUB_TOKEN = a fine-grained GitHub token
//      limited to VLiu314/kalshi_data, with "Actions: Read and write" permission.
//   3. Settings -> Triggers -> Cron Triggers: add "47 10 * * *" (daily snapshot) and "13 * * * *"
//      (hourly near-close watcher). Each cron starts the workflow mapped to it in WORKFLOWS below.
// Optional variables: REPO (default VLiu314/kalshi_data), REF (default main).
// The daily workflow skips if today's snapshot is already in R2, so the GitHub crons can stay as a backup.
// The watch workflow queues behind a running one, so a duplicate start only adds one short check.
const WORKFLOWS = { "47 10 * * *": "daily.yml", "13 * * * *": "watch.yml" };

export default {
  async scheduled(event, env, ctx) {
    const workflow = WORKFLOWS[event.cron];
    if (workflow) ctx.waitUntil(dispatch(env, workflow));
  },
  // The public URL does nothing (so nobody can trigger runs); test with "Trigger scheduled event"
  // in the dashboard, then check the Actions tab for a workflow_dispatch run.
  async fetch() {
    return new Response("kalshi_data dispatcher: runs on its cron trigger only\n");
  },
};

async function dispatch(env, workflow) {
  const repo = env.REPO || "VLiu314/kalshi_data";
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
