// This function is deliberately self-contained: Chrome serializes it for the
// isolated world. It reads rendered DOM only and never calls a site API.
export function collectRenderedPosts(source, options = {}) {
  const limit = Math.max(1, Math.min(100, Number(options.limit) || 100));
  const detailPostId = source === "reddit" && typeof options.detailPostId === "string"
    ? options.detailPostId.toLowerCase() : "";
  const posts = [];
  const seen = new Set();
  const visible = (node) => Boolean(node && node.getClientRects().length
    && getComputedStyle(node).display !== "none" && getComputedStyle(node).visibility !== "hidden");
  const text = (node, max = 8000) => (node ? (node.innerText || node.textContent || "") : "").trim().slice(0, max);
  // X's 2026 layout uses plain <article> per post; other sources keep their own markers.
  const isPost = (node) => node.closest(source === "x_twitter"
    ? 'shreddit-post, .thing[data-fullname], article, .post-container'
    : 'shreddit-post, .thing[data-fullname], article[data-testid="tweet"], .post-container');
  const visibleOutsidePosts = (selector) => [...document.querySelectorAll(selector)]
    .filter((node) => visible(node) && !isPost(node));
  const result = (pause = null) => ({ posts, pause, url: location.href, ready: document.readyState !== "loading" });
  if (!((source === "reddit" && ["www.reddit.com", "old.reddit.com"].includes(location.hostname))
      || (source === "x_twitter" && location.hostname === "x.com")
      || (source === "tgstat" && location.hostname === "tgstat.ru"))) {
    return result("The collection tab navigated outside its expected source.");
  }
  if (visibleOutsidePosts('iframe[src*="captcha" i], iframe[title*="challenge" i], #captcha, #px-captcha, #challenge-running, #challenge-form, .cf-challenge, input[name*="captcha" i], [data-testid*="captcha" i], form[action*="challenge" i]').length) {
    return result("CAPTCHA or browser challenge: resolve it manually, then explicitly resume this source.");
  }
  // X collection only ever opens /search; any other path means X redirected the
  // tab (e.g. logged-out users go to /i/jf/onboarding/web?mode=login).
  if (source === "x_twitter" && location.pathname !== "/search") {
    return result(`X redirected the search to ${location.pathname.slice(0, 80)}: sign in to x.com in this Chrome profile, then explicitly resume this source.`);
  }
  if (/^\/(?:login|account\/login|i\/flow\/login)(?:\/|$)/i.test(location.pathname)
      || visibleOutsidePosts('input[type="password"], [data-testid="LoginForm_Login_Button"]').length) {
    return result("Login is required: sign in manually, then explicitly resume this source.");
  }
  const notices = visibleOutsidePosts('h1, h2, [role="alert"], [role="dialog"], [aria-modal="true"], [data-testid="emptyState"], [data-testid="empty_state_header_text"], [data-testid="error-detail"], [data-testid="error-message"], #message, #error-page, .error-page, .alert, .infobar, .reddit-infobar, main > p, body > p, body > div > p');
  for (const notice of notices) {
    const message = text(notice, 1600);
    if (/captcha|(?:verify|confirm) (?:that )?you(?:'re| are) (?:a )?human|checking your browser|complete the security check|performing security verification|verifies you are not a bot/i.test(message)) {
      return result("CAPTCHA or browser challenge: resolve it manually, then explicitly resume this source.");
    }
    if (/rate limit (?:exceeded|reached)|too many requests|you(?:'ve| have) been blocked|blocked by (?:network security|a security)|access (?:is )?denied|request (?:has been )?blocked|requests in demo mode have ended|whoa there, pardner|this community is (?:private|banned)|you must be invited to visit/i.test(message)) {
      return result("The site reports an access block or rate limit. Explicitly resume only after it is resolved.");
    }
    if (/(?:sign|log) in to (?:x\b|twitter\b|reddit\b)|log in or sign up to continue|you must (?:be logged|log) in/i.test(message)
        || (notice.matches('[role="dialog"], [aria-modal="true"]') && /(?:log|sign) in|create (?:an )?account/i.test(message))) {
      return result("Login is required: sign in manually, then explicitly resume this source.");
    }
  }
  const observedDate = (raw) => {
    if (typeof raw !== "string" || !raw.trim()) return "";
    let value;
    if (/^\d{10,13}(?:\.\d+)?$/.test(raw)) {
      const number = Number(raw);
      value = number < 1e12 ? number * 1000 : number;
    } else value = Date.parse(raw);
    return Number.isFinite(value) && Math.abs(value) <= 8.64e15 ? new Date(value).toISOString() : "";
  };
  const externalURL = (raw, absolute = false) => {
    try {
      const url = absolute ? new URL(raw) : new URL(raw, location.href);
      if (!["http:", "https:"].includes(url.protocol) || url.username || url.password
          || /(^|\.)(?:reddit\.com|redd\.it|x\.com|twitter\.com|t\.me|ttttt\.me|telegram\.me|tgstat\.ru|tgstat\.com)$/.test(url.hostname)) return "";
      return url.href.slice(0, 2000);
    } catch { return ""; }
  };
  if (source === "reddit") {
    if (detailPostId && location.pathname.match(/^\/r\/[A-Za-z0-9_]{1,21}\/comments\/([a-z0-9]+)(?:\/|$)/i)?.[1]?.toLowerCase() !== detailPostId) {
      return result();
    }
    const cards = document.querySelectorAll('shreddit-post, .thing[data-fullname^="t3_"]');
    for (const card of cards) {
      if (posts.length >= limit) break;
      if (!visible(card) || card.parentElement?.closest('shreddit-post, .thing[data-fullname]')) continue;
      const ownNodes = (selector) => [...card.querySelectorAll(selector)]
        .filter((node) => isPost(node) === card);
      const flag = (name) => card.hasAttribute(name) && !/^(?:false|0)$/i.test(card.getAttribute(name));
      if (card.matches(".stickied, .over18") || ["stickied", "is-stickied", "nsfw", "is-nsfw", "removed", "is-removed"].some(flag)
          || card.getAttribute("removed-by-category") || card.getAttribute("data-removed-by-category")) continue;
      const rawLink = card.getAttribute("permalink") || card.getAttribute("data-permalink")
        || ownNodes('a[slot="title"], a[data-click-id="comments"], a.comments, a[href*="/comments/"]')[0]?.getAttribute("href");
      let permalink;
      try { permalink = new URL(rawLink, location.href); } catch { continue; }
      if (!["www.reddit.com", "old.reddit.com", "reddit.com"].includes(permalink.hostname)
          || permalink.protocol !== "https:") continue;
      const match = permalink.pathname.match(/^\/r\/([A-Za-z0-9_]{1,21})\/comments\/([a-z0-9]+)(?:\/|$)/i);
      if (!match) continue;
      const id = match[2].toLowerCase();
      if (detailPostId && id !== detailPostId) continue;
      const observedID = card.getAttribute("id") || card.getAttribute("data-fullname") || "";
      if (/^t3_/i.test(observedID) && observedID.slice(3).toLowerCase() !== id) continue;
      const authorLink = ownNodes('a.author, a[href^="/user/"], a[href^="/u/"]')[0];
      const author = (card.getAttribute("author") || card.getAttribute("data-author")
        || authorLink?.getAttribute("href")?.match(/^\/(?:user|u)\/([^/]+)\/?$/)?.[1] || "").trim();
      const title = (card.getAttribute("post-title") || text(ownNodes('a[slot="title"], [slot="title"], a.title, h3')[0], 300)).trim().slice(0, 300);
      const body = text(ownNodes('[slot="text-body"], .usertext-body, [data-click-id="text"]').find(visible));
      if (body === "[removed]" || body === "[deleted]") continue;
      const created = observedDate(card.getAttribute("created-timestamp")
        || ownNodes("time[datetime]")[0]?.getAttribute("datetime") || "");
      if (seen.has(id) || !/^[A-Za-z0-9_-]{1,40}$/.test(author) || !created || !(title || body)) continue;
      let external = externalURL(card.getAttribute("content-href") || "");
      if (!external) {
        for (const anchor of ownNodes('a.title[href], [slot="text-body"] a[href], .usertext-body a[href]')) {
          external = externalURL(anchor.getAttribute("href") || "");
          if (external) break;
        }
      }
      seen.add(id);
      posts.push({ id, title, text: body, author, display_name: "", subreddit: match[1],
        url: `https://www.reddit.com${permalink.pathname}`, created_at: created, external_url: external });
    }
  } else if (source === "tgstat") {
    // Card stamps look like "1 Dec, 09:50" in Moscow time (UTC+3), with the
    // year only for past years. Mirrors protocol.parseTgstatDate; inlined
    // because this function is serialized into the page on its own.
    const tgstatDate = (raw) => {
      const months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
      const m = (raw || "").trim().match(/^(\d{1,2}) ([A-Za-z]{3})[a-z]*\.?(?: (\d{4}))?,? (\d{1,2}):(\d{2})$/);
      const month = m ? months.indexOf(m[2].toLowerCase()) : -1;
      if (month < 0) return "";
      const now = Date.now();
      const at = (year) => Date.UTC(year, month, Number(m[1]), Number(m[4]) - 3, Number(m[5]));
      let value = at(m[3] ? Number(m[3]) : new Date(now).getUTCFullYear());
      if (!m[3] && value > now + 86_400_000) value = at(new Date(now).getUTCFullYear() - 1);
      return Number.isFinite(value) ? new Date(value).toISOString() : "";
    };
    for (const card of document.querySelectorAll(".post-container")) {
      if (posts.length >= limit) break;
      let identity = null;
      for (const anchor of card.querySelectorAll("a[href]")) {
        let url;
        try { url = new URL(anchor.getAttribute("href"), location.href); } catch { continue; }
        const match = url.hostname.endsWith("tgstat.ru") || url.hostname.endsWith("tgstat.com")
          ? url.pathname.match(/^(?:\/[a-z]{2})?\/channel\/@([A-Za-z][A-Za-z0-9_]{3,31})\/(\d{1,12})\/?$/)
          : /^(?:t|ttttt|telegram)\.me$/.test(url.hostname)
            ? url.pathname.match(/^\/([A-Za-z][A-Za-z0-9_]{3,31})\/(\d{1,12})\/?$/) : null;
        if (match) { identity = match; break; }
      }
      const bodyNode = [...card.querySelectorAll(".post-text")].find((node) => text(node));
      const created = tgstatDate(text(card.querySelector(".post-header small"), 40));
      if (!identity || !bodyNode || !created) continue;
      const [, channel, postId] = identity;
      const id = `${channel}/${postId}`;
      if (seen.has(id)) continue;
      let external = "";
      for (const anchor of card.querySelectorAll(".post-body a[href]")) {
        external = externalURL(anchor.getAttribute("href") || "");
        if (external) break;
      }
      seen.add(id);
      posts.push({ id, title: "", text: text(bodyNode), author: channel,
        display_name: text(card.querySelector(".post-header h5"), 200), subreddit: "",
        url: `https://t.me/${channel}/${postId}`, created_at: created, external_url: external });
    }
  } else {
    // X ships two layouts: the classic one (article[data-testid="tweet"],
    // time[datetime]) and the 2026 one (plain <article>, quoted posts as nested
    // articles, date only as link text). Read both from structure, not text.
    // The 2026 layout wraps the whole post in a role=link div, so a quote
    // frame only counts when it sits inside the post card.
    const quoted = (node, card) => {
      if (node.closest("article") !== card) return true;
      const frame = node.closest('[role="link"][tabindex="0"]:not(a), [data-testid="quoteTweet"], [data-testid="quotedTweet"]');
      return Boolean(frame && frame !== card && card.contains(frame));
    };
    // X status IDs are snowflakes: the top bits are milliseconds since the X epoch.
    const snowflakeDate = (id) => {
      try { return new Date(Number((BigInt(id) >> 22n) + 1288834974657n)).toISOString(); } catch { return ""; }
    };
    for (const card of document.querySelectorAll("article")) {
      if (posts.length >= limit) break;
      if (!visible(card) || card.parentElement?.closest("article")) continue;
      const own = (selector) => [...card.querySelectorAll(selector)].filter((node) => !quoted(node, card));
      let identity = null;
      let created = "";
      for (const anchor of own("a[href]")) {
        let url;
        try { url = new URL(anchor.getAttribute("href"), location.href); } catch { continue; }
        const match = url.pathname.match(/^\/([A-Za-z0-9_]{1,15})\/status\/(\d{1,30})\/?$/);
        if (url.origin !== "https://x.com" || !match) continue;
        identity = match;
        created = observedDate(anchor.querySelector("time[datetime]")?.getAttribute("datetime") || "")
          || snowflakeDate(match[2]);
        break;
      }
      const bodyNode = own('[data-testid="tweetText"]')[0] || own("div[lang]")[0];
      const body = text(bodyNode);
      if (!identity || !created || !body || seen.has(identity[2])) continue;
      const [, author, id] = identity;
      const authorAnchor = own("a[href]").find((anchor) => {
        try {
          return new URL(anchor.getAttribute("href"), location.href).pathname.toLowerCase() === `/${author.toLowerCase()}`
            && text(anchor, 200) && !text(anchor, 200).startsWith("@");
        } catch { return false; }
      });
      let external = "";
      for (const anchor of bodyNode.querySelectorAll("a[href]")) {
        external = externalURL(anchor.getAttribute("data-expanded-url") || "", true)
          || externalURL(anchor.getAttribute("title") || "", true)
          || externalURL(anchor.getAttribute("href") || "");
        if (external) break;
      }
      seen.add(id);
      posts.push({ id, title: "", text: body, author, display_name: text(authorAnchor, 200), subreddit: "",
        url: `https://x.com/${author}/status/${id}`, created_at: created, external_url: external });
    }
  }
  // Capture first, scroll second: X can discard earlier cards while virtualizing.
  if (options.scroll === true && !detailPostId) window.scrollBy(0, Math.max(600, Math.round(innerHeight * 0.85)));
  return result();
}

// Types the query into TGStat's own search form and submits it, exactly as a
// person would; the POST navigation then renders the 20 newest matches.
export function submitTgstatSearch(query) {
  if (location.hostname !== "tgstat.ru") return { submitted: false, reason: "The tab is not on tgstat.ru." };
  const input = document.querySelector('form input[name="q"]');
  const form = input?.form;
  if (!input || !form) return { submitted: false, reason: "TGStat's search form was not found. Check that you are signed in, then resume TGStat." };
  input.value = String(query || "").slice(0, 200);
  input.dispatchEvent(new Event("input", { bubbles: true }));
  form.requestSubmit();
  return { submitted: true };
}

// Telegram Web (web.telegram.org/a): opens one public chat through the app's own
// search box, exactly as a person would — the web app ignores chat links in the
// address bar. Self-contained for chrome.scripting; returns once the chat header
// shows or the search finds no exact @handle match.
export async function openTelegramChat(handle) {
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  if (location.hostname !== "web.telegram.org") return { opened: false, pause: "The collection tab left web.telegram.org." };
  if (document.querySelector("#auth-qr-form, #auth-phone-number-form, .auth-form, #auth-pages")) {
    return { opened: false, pause: "Sign in to web.telegram.org in this Chrome profile, then explicitly resume Telegram Web." };
  }
  const input = document.querySelector("#telegram-search-input, .SearchInput input");
  if (!input) return { opened: false, reason: "Telegram Web's search box was not found." };
  const setValue = (value) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  };
  input.focus();
  setValue("");
  await sleep(300);
  setValue(handle);
  const wanted = String(handle).toLowerCase();
  let hit = null;
  for (let attempt = 0; attempt < 12 && !hit; attempt += 1) {
    await sleep(600);
    hit = [...document.querySelectorAll(".search-section .ListItem")]
      .find((item) => (item.querySelector(".handle")?.textContent || "").trim().toLowerCase() === wanted);
  }
  if (!hit) return { opened: false, reason: `@${handle} was not found by Telegram search.` };
  const target = hit.querySelector(".ListItem-button") || hit;
  target.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
  target.click();
  for (let attempt = 0; attempt < 15; attempt += 1) {
    await sleep(500);
    if (document.querySelector(".MessageList .Message")) break;
  }
  await sleep(1200);
  return { opened: true, title: (document.querySelector(".MiddleHeader .fullName")?.textContent || "").trim().slice(0, 200) };
}

// Reads the rendered messages of the open chat. Telegram Web shows only "12:01"
// per message under a day header ("Today", "Yesterday", "Monday", "December 3",
// "December 3, 2025"), so the timestamp is rebuilt in the browser's time zone.
export function readTelegramChat(handle, options = {}) {
  const minChars = Math.max(0, Number(options.minChars) || 0);
  const maxAgeMs = Math.max(1, Number(options.maxAgeHours) || 48) * 3_600_000;
  const now = new Date();
  const posts = [];
  const result = (pause = null) => ({ posts, pause, url: location.href, ready: document.readyState !== "loading" });
  if (location.hostname !== "web.telegram.org") return result("The collection tab left web.telegram.org.");
  const months = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"];
  const weekdays = ["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"];
  const dayStart = (raw) => {
    const label = String(raw || "").trim().toLowerCase();
    const base = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    if (label === "today") return base;
    if (label === "yesterday") return new Date(base.getTime() - 86_400_000);
    const weekday = weekdays.indexOf(label);
    if (weekday >= 0) {
      const back = (base.getDay() - weekday + 7) % 7 || 7;
      return new Date(base.getTime() - back * 86_400_000);
    }
    const match = label.match(/^([a-z]+) (\d{1,2})(?:, (\d{4}))?$/);
    if (!match || months.indexOf(match[1]) < 0) return null;
    let date = new Date(match[3] ? Number(match[3]) : now.getFullYear(), months.indexOf(match[1]), Number(match[2]));
    if (!match[3] && date > base) date = new Date(date.getFullYear() - 1, date.getMonth(), date.getDate());
    return date;
  };
  const at = (day, rawTime) => {
    const match = String(rawTime || "").trim().match(/^(\d{1,2}):(\d{2})(?:\s*([AP]M))?$/i);
    if (!day || !match) return "";
    let hours = Number(match[1]) % (match[3] ? 12 : 24);
    if (match[3] && match[3].toUpperCase() === "PM") hours += 12;
    const value = new Date(day.getFullYear(), day.getMonth(), day.getDate(), hours, Number(match[2]));
    return Number.isFinite(value.getTime()) ? value.toISOString() : "";
  };
  const externalURL = (raw) => {
    try {
      const url = new URL(raw, location.href);
      if (!["http:", "https:"].includes(url.protocol) || url.username || url.password
          || /(^|\.)(?:t\.me|telegram\.me|telegram\.org)$/.test(url.hostname)) return "";
      return url.href.slice(0, 2000);
    } catch { return ""; }
  };
  for (const group of document.querySelectorAll(".MessageList .message-date-group")) {
    const day = dayStart(group.querySelector(".sticky-date")?.textContent);
    for (const message of group.querySelectorAll(".Message[data-message-id]")) {
      const id = message.getAttribute("data-message-id") || "";
      const body = message.querySelector(".text-content");
      if (!/^\d{1,12}$/.test(id) || !body) continue;
      // The time/views label renders inside the text block; cut it off the end.
      let text = (body.innerText || body.textContent || "").trim();
      const meta = (body.querySelector(".MessageMeta")?.innerText || "").trim();
      if (meta && text.endsWith(meta)) text = text.slice(0, -meta.length).trim();
      text = text.slice(0, 8000);
      if (text.length < minChars) continue;
      const created = at(day, message.querySelector(".message-time")?.textContent);
      if (!created || now - new Date(created) > maxAgeMs) continue;
      let external = "";
      for (const anchor of body.querySelectorAll("a[href]")) {
        external = externalURL(anchor.getAttribute("href"));
        if (external) break;
      }
      posts.push({ id: `${handle}/${id}`, title: "", text, author: handle, display_name: String(options.title || "").slice(0, 200),
        subreddit: "", url: `https://t.me/${handle}/${id}`, created_at: created, external_url: external });
    }
  }
  return result();
}
