#!/usr/bin/env node
/*
 * Builds the static mock-up.
 *   node website-mockup/src/build.js
 *
 * Each file in src/pages/*.html starts with a meta comment:
 *   <!--meta {"title": "About", "nav": "about", "desc": "...", "heroOverlay": false, "visit": true, "css": ["pages-about.css"]} -->
 *   heroOverlay: true = transparent white nav over a dark full-bleed hero; false = solid white nav (page gets top padding)
 *   css: optional extra stylesheets from assets/css/ (page-group styles; keep site.css for shared components)
 * and is wrapped in the shared layout (nav, Plan A Visit card, footer).
 * Output: website-mockup/<name>.html  (flat files, relative links — opens straight from disk).
 *
 * Shared blocks you can drop into any page:
 *   <!-- @connect -->   "Ways We Connect" (LFC's shared block)
 *   <!-- @visit -->     Plan A Visit card (added automatically before the footer unless "visit": false)
 *   <!-- @involved -->  "Ready to get involved?" (LFC's shared block on Give + Ministries)
 */
const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..');
const PAGES = path.join(__dirname, 'pages');

const NAV = [
  ['about', 'About', 'about.html'],
  ['ministries', 'Ministries', 'ministries.html'],
  ['events', 'Events', 'events.html'],
  ['sermons', 'Messages', 'sermons.html'],
  ['give', 'Give', 'give.html'],
];

const ICONS = {
  facebook: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M13.5 21v-7.5h2.6l.4-3h-3V8.6c0-.9.3-1.5 1.6-1.5h1.6V4.4c-.3 0-1.2-.1-2.3-.1-2.3 0-3.9 1.4-3.9 4v2.2H8v3h2.6V21h2.9z"/></svg>',
  instagram: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="3.5" y="3.5" width="17" height="17" rx="5"/><circle cx="12" cy="12" r="4"/><circle cx="17.3" cy="6.7" r="1" fill="currentColor" stroke="none"/></svg>',
  youtube: '<svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M21.6 7.2a2.5 2.5 0 0 0-1.8-1.8C18.2 5 12 5 12 5s-6.2 0-7.8.4A2.5 2.5 0 0 0 2.4 7.2C2 8.8 2 12 2 12s0 3.2.4 4.8a2.5 2.5 0 0 0 1.8 1.8C5.8 19 12 19 12 19s6.2 0 7.8-.4a2.5 2.5 0 0 0 1.8-1.8c.4-1.6.4-4.8.4-4.8s0-3.2-.4-4.8zM10 15V9l5.2 3L10 15z"/></svg>',
};

const SOCIAL = {
  facebook: 'https://www.facebook.com/lakelandfamilychurch/',
  instagram: 'https://www.instagram.com/lakelandfamilychurch/',
  youtube: 'https://www.youtube.com/channel/UCOFTfEtwJRl6gp4eUZ4ARwA',
};

function nav(meta) {
  const links = NAV.map(([key, label, href]) =>
    `<a href="${href}"${meta.nav === key ? ' aria-current="page"' : ''}>${label}</a>`).join('\n        ');
  return `
  <header class="nav${meta.heroOverlay ? ' nav--overlay' : ''}">
    <div class="nav__inner">
      <a class="nav__logo" href="index.html" aria-label="Lakeland Family Church home">
        <img class="logo-color" src="images/brand/lfc-logo-primary.png" alt="Lakeland Family Church logo" width="2251" height="872">
        <img class="logo-white" src="images/brand/lfc-logo-primary.png" alt="" width="2251" height="872">
      </a>
      <nav class="nav__links" aria-label="Main">
        ${links}
      </nav>
      <div class="nav__cta">
        <a class="btn btn--sm" href="visit.html">Plan A Visit</a>
        <button class="nav__toggle" type="button" aria-label="Open menu" aria-controls="mobile-menu" aria-expanded="false"><span></span><span></span><span></span></button>
      </div>
    </div>
  </header>
  <div class="mobile-menu" id="mobile-menu" aria-label="Mobile navigation" inert>
    <a href="index.html">Home</a>
    ${NAV.map(([, label, href]) => `<a href="${href}">${label}</a>`).join('\n    ')}
    <a class="btn btn--block" href="visit.html">Plan A Visit</a>
  </div>`;
}

const PARTIALS = {
  connect: `
  <section class="section" id="ways-we-connect">
    <div class="container">
      <div class="split-head reveal">
        <div>
          <span class="tag">Find and follow</span>
          <h2 class="h-section">Ways We <span class="accent">Connect</span></h2>
        </div>
      </div>
      <div class="tiles">
        <a class="tile reveal" href="visit.html">
          <img src="images/worship-01.jpg" alt="" loading="lazy">
          <div class="tile__body">
            <div class="tile__title">Sunday Services</div>
            <div class="tile__text">Our Sunday worship service is a great place to get started at LFC. You can expect a time of worship and a challenging sermon from God's Word. We also have ministry specifically for your kids! Join us at 10 AM this Sunday.<span class="tile__more">Visit us</span></div>
          </div>
        </a>
        <div class="tile reveal" tabindex="0">
          <img src="images/fellowship-13.jpg" alt="" loading="lazy">
          <div class="tile__body">
            <div class="tile__title">Ohana Groups</div>
            <div class="tile__text">Life is just better in community and that's what Ohana Groups are all about. Find people and grow closer to Jesus in an Ohana Group.</div>
          </div>
        </div>
        <a class="tile reveal" href="ministries.html">
          <img src="images/stage-band-02.jpg" alt="" loading="lazy">
          <div class="tile__body">
            <div class="tile__title">Ministries</div>
            <div class="tile__text">There is a place for you at LFC!  From Youth, Kids, Tech, Worship and more, there is somewhere you can get plugged in.<span class="tile__more">See all ministries</span></div>
          </div>
        </a>
      </div>
    </div>
  </section>`,

  involved: `
  <section class="section section--dark">
    <div class="container">
      <div class="two-col">
        <div class="stack reveal">
          <span class="tag tag--white">Get Involved</span>
          <h2 class="h-section">Ready to get involved?</h2>
          <p>If you would like more information, or would like to be involved in one of our ministries, please email our Administrative Coordinator at <a class="text-link" href="mailto:admin@lakelandfamilychurch.com">admin@lakelandfamilychurch.com</a>. Someone will promptly get with you on the next steps!</p>
          <a class="btn" href="mailto:admin@lakelandfamilychurch.com?subject=Website%20Get%20Involved%20Inquiry">Get more info</a>
        </div>
        <div class="two-col__media reveal"><img src="images/outreach-08.jpg" alt="Four smiling volunteers in yellow LFC shirts" loading="lazy"></div>
      </div>
    </div>
  </section>`,

  visit: `
  <section class="visit" id="plan-a-visit">
    <img class="visit__bg" src="images/worship-05.jpg" alt="" loading="lazy">
    <div class="visit__card reveal">
      <span class="tag">Visit Us</span>
      <h2 class="h-section">Plan A Visit</h2>
      <ul class="visit__rows">
        <li><b>Sundays</b><span>10 AM</span></li>
        <li><b>Youth</b><span>Wednesdays — see youth details</span></li>
        <li><b>Location</b><span>101 West Main Street, Suite 150<br>Lakeland, FL 33815</span></li>
      </ul>
      <a class="btn" href="visit.html">Plan A Visit</a>
    </div>
  </section>`,
};

function footer() {
  return `
  <footer class="footer">
    <div class="container">
      <div class="footer__top">
        <div class="footer__brand">
          <a href="index.html"><img src="images/brand/lfc-logo-primary.png" alt="Lakeland Family Church logo" loading="lazy"></a>
          <p>Our heartbeat is to help people find and follow Jesus.</p>
          <a class="footer__email" href="mailto:admin@lakelandfamilychurch.com?subject=New%20Website%20Inquiry">admin@lakelandfamilychurch.com</a>
          <div class="footer__social">
            <a href="${SOCIAL.facebook}" target="_blank" rel="noopener" aria-label="Facebook">${ICONS.facebook}</a>
            <a href="${SOCIAL.instagram}" target="_blank" rel="noopener" aria-label="Instagram">${ICONS.instagram}</a>
            <a href="${SOCIAL.youtube}" target="_blank" rel="noopener" aria-label="YouTube">${ICONS.youtube}</a>
          </div>
        </div>
        <div>
          <h4>About</h4>
          <ul>
            <li><a href="about.html#section-team">Our Staff</a></li>
            <li><a href="about.html#section-core-values">Our Values</a></li>
            <li><a href="about.html#section-beliefs">Our Beliefs</a></li>
          </ul>
        </div>
        <div>
          <h4>Ministries</h4>
          <ul>
            <li><a href="ministries-volunteer-groups.html">Volunteer Groups</a></li>
            <li><a href="ministries-worship-arts.html">Worship Arts</a></li>
            <li><a href="ministries-youth-ministry.html">Youth Ministry</a></li>
            <li><a href="ministries-mission-outreach.html">Mission &amp; Outreach</a></li>
            <li><a href="ministries-kids-ministry.html">Kid’s Ministry</a></li>
          </ul>
        </div>
        <div>
          <h4>Get Involved</h4>
          <ul>
            <li><a href="breakthrough.html">Breakthrough</a></li>
            <li><a href="ministries.html#section-prayer-form">Prayer</a></li>
            <li><a href="events.html">Events</a></li>
            <li><a href="sermons.html">Sermons</a></li>
            <li><a href="give.html">Give</a></li>
            <li><a href="visit.html">Visit</a></li>
          </ul>
        </div>
      </div>
      <p class="footer__bottom">© <span data-year>2026</span> Lakeland Family Church. All rights reserved.</p>
    </div>
  </footer>`;
}

function layout(meta, body) {
  const title = meta.title ? `${meta.title} - Lakeland Family Church` : 'Lakeland Family Church - Lakeland, FL';
  const visit = meta.visit === false || body.includes('<!-- @visit -->') ? '' : PARTIALS.visit;
  body = body.replace(/<!-- @(\w+) -->/g, (m, name) => {
    if (!PARTIALS[name]) throw new Error(`Unknown partial @${name}`);
    return PARTIALS[name];
  });
  return `<!DOCTYPE html>
<html lang="en" class="no-js">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex, nofollow, noarchive">
  <title>${title}</title>
  <meta name="description" content="${(meta.desc || '').replace(/"/g, '&quot;')}">
  <link rel="icon" href="images/brand/lfc-favicon-32.png">
  <link rel="preconnect" href="https://api.fontshare.com">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link rel="stylesheet" href="https://api.fontshare.com/v2/css?f[]=general-sans@400,500,600&display=swap">
  <link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Caveat:wght@400;500&family=Geist:wght@400;500;600&display=swap">
  <link rel="stylesheet" href="assets/css/site.css">
${(meta.css || []).map(c => `  <link rel="stylesheet" href="assets/css/${c}">\n`).join('')}</head>
<body class="${meta.heroOverlay ? 'has-overlay-nav' : 'has-solid-nav'}${meta.bodyClass ? ' ' + meta.bodyClass : ''}">
<svg width="0" height="0" aria-hidden="true" focusable="false" style="position:absolute;overflow:hidden">
  <defs>
    <filter id="brand-navy" color-interpolation-filters="sRGB">
      <feColorMatrix type="matrix" values="1 0 0 0 0  1 0 0 0 0  1 0 0 0 0  0 0 0 1 0"/>
      <feComponentTransfer>
        <feFuncR type="discrete" tableValues="0.0784 1"/><feFuncG type="discrete" tableValues="0.1686 1"/><feFuncB type="discrete" tableValues="0.2706 1"/>
      </feComponentTransfer>
    </filter>
    <filter id="brand-white" color-interpolation-filters="sRGB">
      <feColorMatrix type="matrix" values="1 0 0 0 0  1 0 0 0 0  1 0 0 0 0  0 0 0 1 0"/>
      <feComponentTransfer>
        <feFuncR type="discrete" tableValues="1 0.0784"/><feFuncG type="discrete" tableValues="1 0.1686"/><feFuncB type="discrete" tableValues="1 0.2706"/>
      </feComponentTransfer>
    </filter>
  </defs>
</svg>
<a class="skip-link" href="#main-content">Skip to content</a>
${nav(meta)}
  <main id="main-content" tabindex="-1">
${body.trim().replace(/<!--[\s\S]*?-->/g, '').replace(/[ \t]+$/gm, '')}
${visit}
  </main>
${footer()}
  <script src="assets/js/config.js"></script>
  <script src="assets/js/site.js"></script>
  <script src="assets/js/visit.js"></script>
</body>
</html>
`;
}

let count = 0;
for (const file of fs.readdirSync(PAGES).filter(f => f.endsWith('.html')).sort()) {
  const src = fs.readFileSync(path.join(PAGES, file), 'utf8');
  const m = src.match(/^\s*<!--meta\s+(\{[\s\S]*?\})\s*-->/);
  if (!m) throw new Error(`${file}: missing <!--meta {...} --> header`);
  const meta = JSON.parse(m[1]);
  const html = layout(meta, src.slice(m[0].length));
  fs.writeFileSync(path.join(ROOT, file), html);
  count++;
}
console.log(`Built ${count} page(s) into ${ROOT}`);
