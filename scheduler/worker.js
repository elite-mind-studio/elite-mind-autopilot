// Elite Mind posting scheduler (Cloudflare Worker, free plan). Replaces Vercel Cron, which was switched
// off on Nov 27 2026. One cron tick every 15 minutes; each tick starts the GitHub workflows whose slot
// matches the current UTC time. The workflows' own guard skips a slot that already ran, so the GitHub
// backup timer can stay on. Deploy with: python scheduler/deploy.py
const REPO = "elite-mind-studio/elite-mind-autopilot";

// UTC slot, optional weekday (0 = Sunday), workflow file, inputs. Same times as dashboard/vercel.json,
// rounded to the 15-minute tick (posts land in US Eastern prime time).
const SLOTS = [
  { at: "16:30", workflow: "autopilot.yml", inputs: { format: "short", series: "false", random_delay: "false" } }, // Elite 11:30 am ET
  { at: "20:00", workflow: "autopilot.yml", inputs: { format: "short", series: "false", random_delay: "false" } }, // Elite 3 pm ET (off in recovery mode)
  { at: "00:00", workflow: "autopilot.yml", inputs: { format: "short", series: "true", random_delay: "false" } },  // Elite 7 pm ET series
  { at: "15:30", day: 5, workflow: "autopilot.yml", inputs: { format: "long", series: "false", random_delay: "false" } }, // Elite Friday long
  { at: "23:00", day: 2, workflow: "autopilot.yml", inputs: { format: "long", series: "false", random_delay: "false" } }, // Elite Tuesday long, 6 pm ET
  { at: "23:00", day: 0, workflow: "autopilot.yml", inputs: { format: "long", series: "false", random_delay: "false" } }, // Elite Sunday long, 6 pm ET
  { at: "15:45", workflow: "headline.yml", inputs: { mode: "short" } },  // Headline morning Short
  { at: "20:15", workflow: "headline.yml", inputs: { mode: "full" } },   // Headline afternoon (a Short while long videos are off)
  { at: "23:30", workflow: "headline.yml", inputs: { mode: "short" } },  // Headline evening Short
  { at: "04:30", day: 0, workflow: "research.yml", inputs: {} },         // weekly research
  { at: "15:00", day: 0, workflow: "compilation.yml", inputs: {} },      // weekly compilation
];

function due(time) {
  // Round to the nearest quarter hour, so a tick that fires a little late still matches its slot
  const t = new Date(Math.round(time / 900000) * 900000);
  const hhmm = `${String(t.getUTCHours()).padStart(2, "0")}:${String(t.getUTCMinutes()).padStart(2, "0")}`;
  return SLOTS.filter((s) => s.at === hhmm && (s.day === undefined || s.day === t.getUTCDay()));
}

async function dispatch(env, slot) {
  const r = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/${slot.workflow}/dispatches`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${env.GITHUB_DISPATCH_TOKEN}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "elite-mind-scheduler",
    },
    body: JSON.stringify({ ref: "main", inputs: slot.inputs }),
  });
  console.log(`${slot.at} ${slot.workflow} -> ${r.status}`);
  if (!r.ok) console.log(await r.text());
}

export default {
  async scheduled(event, env, ctx) {
    for (const slot of due(event.scheduledTime)) ctx.waitUntil(dispatch(env, slot));
  },
  // Health check only: shows what runs next. It never starts a workflow (no secret needed to view it).
  async fetch() {
    const now = Date.now();
    const next = [];
    for (let i = 1; i <= 96 * 7 && next.length < 5; i++) {
      for (const s of due(now + i * 900000)) next.push(`${new Date(Math.round((now + i * 900000) / 900000) * 900000).toISOString()} ${s.workflow} ${JSON.stringify(s.inputs)}`);
    }
    return new Response(`Elite Mind scheduler OK (${SLOTS.length} slots). Next:\n${next.join("\n")}\n`);
  },
};
