// Elite Mind posting scheduler (Cloudflare Worker, free plan). Replaces Vercel Cron, which was switched
// off on Nov 27 2026. One cron tick every 15 minutes; each tick starts the GitHub workflows whose slot
// matches the current UTC time. The workflows' own guard skips a slot that already ran, so the GitHub
// backup timer can stay on. Deploy with: python scheduler/deploy.py
const REPO = "elite-mind-studio/elite-mind-autopilot";

// UTC slot, optional weekday (0 = Sunday), workflow file, inputs. Same times as dashboard/vercel.json,
// rounded to the 15-minute tick (posts land in US Eastern prime time).
const SLOTS = [
  // 4 Elite Shorts a day from Dec 24 2026 (owner): 9:30 am, 11:30 am, 3 pm explainers and the 7 pm series
  { at: "14:30", workflow: "autopilot.yml", inputs: { format: "short", series: "false", random_delay: "false" } }, // Elite 9:30 am ET
  { at: "16:30", workflow: "autopilot.yml", inputs: { format: "short", series: "false", random_delay: "false" } }, // Elite 11:30 am ET
  { at: "20:00", workflow: "autopilot.yml", inputs: { format: "short", series: "false", random_delay: "false" } }, // Elite 3 pm ET (on: repo variable ELITE_THREE_A_DAY=true)
  { at: "00:00", workflow: "autopilot.yml", inputs: { format: "short", series: "true", random_delay: "false" } },  // Elite 7 pm ET series
  // Elite long video every day at 6 pm ET: after the day's Shorts and just before the free picture
  // allowance resets (00:00 UTC), so the Shorts keep their pictures
  { at: "23:00", workflow: "autopilot.yml", inputs: { format: "long", series: "false", random_delay: "false" } },
  // Headline morning slot (15:45) off: back on Jan 1 2027 with 1 Short a day (repo variable HEADLINE_RESUME_ON)
  // 20:15 Headline slot off since Dec 10 2026 (revival: 2 better Shorts a day instead of 3 weak ones)
  { at: "23:30", workflow: "headline.yml", inputs: { mode: "short" } },  // Headline evening Short, 6:30 pm ET
  // Every day: analytics lessons, million-view remakes, trending hashtags (owner, Dec 12)
  { at: "04:30", workflow: "research.yml", inputs: {} },
  // Every 4 hours: views-per-hour takeoff check (phone alert + follow-up queued first)
  { at: "02:45", workflow: "takeoff.yml", inputs: {} },
  { at: "06:45", workflow: "takeoff.yml", inputs: {} },
  { at: "10:45", workflow: "takeoff.yml", inputs: {} },
  { at: "14:45", workflow: "takeoff.yml", inputs: {} },
  { at: "18:45", workflow: "takeoff.yml", inputs: {} },
  { at: "22:45", workflow: "takeoff.yml", inputs: {} },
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

// Early-comment alerts (owner, Dec 24 2026): big channels in our niche. When one posts, a phone alert says
// "comment now"; the owner writes the comment by hand (automated comments get flagged as spam).
const WATCH = {
  "UCU_W0oE_ock8bWKjALiGs8Q": "Charisma on Command", "UCkJEpR7JmS36tajD34Gp4VA": "Psych2Go",
  "UCGq-a57w-aPwyi3pW7XLiHw": "The Diary Of A CEO", "UCIaH-gZIVC432YRjNVvnyCA": "Chris Williamson",
  "UCL_f53ZEJxp8TtlOkHwMV9Q": "Jordan B Peterson", "UC2D2CMWXMOVWx7giW1n3LIg": "Andrew Huberman",
  "UCybBViio_TH_uiFFDJuz5tg": "Einzelganger", "UCiRiQGCHGjDLT9FQXFW0I3A": "Academy of Ideas",
  "UCtUId5WFnN82GdDy7DgaQ7w": "Better Ideas", "UCBIt1VN5j37PVM8LLSuTTlw": "Improvement Pill",
  "UCir93b_ftqInEaDpsWYbo_g": "Practical Psychology", "UCvQECJukTDE2i6aCoMnS-Vg": "Big Think",
  "UC-qsP49Ai2GymJgyKX38l1w": "Robert Greene",
};

async function newUploads(since) {
  // Each channel's free RSS feed (no API quota); videos published since the previous tick
  const found = [];
  await Promise.all(Object.entries(WATCH).map(async ([id, name]) => {
    try {
      const xml = await (await fetch(`https://www.youtube.com/feeds/videos.xml?channel_id=${id}`)).text();
      for (const entry of xml.split("<entry>").slice(1, 4)) {
        const vid = (entry.match(/<yt:videoId>([^<]+)/) || [])[1];
        const title = (entry.match(/<title>([^<]+)/) || [])[1] || "";
        const published = Date.parse((entry.match(/<published>([^<]+)/) || [])[1] || "");
        if (vid && published >= since) found.push({ name, title, url: `https://youtu.be/${vid}` });
      }
    } catch (err) {
      console.log(`feed ${name} failed: ${err}`);
    }
  }));
  return found;
}

export default {
  async scheduled(event, env, ctx) {
    for (const slot of due(event.scheduledTime)) ctx.waitUntil(dispatch(env, slot));
    ctx.waitUntil((async () => {
      for (const v of await newUploads(event.scheduledTime - 15 * 60000)) {
        await dispatch(env, { at: "alert", workflow: "comment_alert.yml",
                              inputs: { channel: v.name, title: v.title.slice(0, 200), url: v.url } });
      }
    })());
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
