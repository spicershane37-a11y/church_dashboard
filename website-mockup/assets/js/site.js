/* Lakeland Family Church mock-up — shared behaviour */
(function () {
  document.documentElement.classList.remove('no-js');
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  /* Buttons: duplicate label for the slide-up hover effect */
  document.querySelectorAll('.btn').forEach(function (b) {
    if (b.querySelector('.btn__label')) return;
    const t = b.textContent.trim();
    if (!b.hasAttribute('aria-label')) b.setAttribute('aria-label', t);
    b.innerHTML = '<span class="btn__label" data-label="' + t.replace(/"/g, '&quot;') + '">' + t + '</span>';
  });

  /* Nav: solid after scroll, mobile toggle */
  const nav = document.querySelector('.nav');
  if (nav) {
    const onScroll = function () { nav.classList.toggle('is-scrolled', window.scrollY > 40); };
    onScroll();
    window.addEventListener('scroll', onScroll, { passive: true });
    const toggle = nav.querySelector('.nav__toggle');
    if (toggle) toggle.addEventListener('click', function () {
      const open = !document.body.classList.contains('menu-open');
      document.body.classList.toggle('menu-open', open);
      nav.classList.toggle('is-open', open);
      toggle.setAttribute('aria-expanded', String(open));
      toggle.setAttribute('aria-label', open ? 'Close menu' : 'Open menu');
      const menu = document.querySelector('.mobile-menu');
      menu.inert = !open;
      document.querySelector('main').inert = open;
      document.querySelector('footer').inert = open;
      if (open) menu.querySelector('a').focus(); else toggle.focus();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && document.body.classList.contains('menu-open') && toggle) toggle.click();
    });
  }

  const menu = document.querySelector('.mobile-menu');
  const menuToggle = document.querySelector('.nav__toggle');
  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Tab' || !document.body.classList.contains('menu-open')) return;
    const links = Array.from(menu.querySelectorAll('a'));
    const controls = [menuToggle].concat(links);
    const at = controls.indexOf(document.activeElement);
    e.preventDefault();
    controls[(at + (e.shiftKey ? -1 : 1) + controls.length) % controls.length].focus();
  });
  window.addEventListener('resize', function () {
    if (window.innerWidth > 960 && document.body.classList.contains('menu-open')) menuToggle.click();
  });
  /* Hero slideshow: crossfade + slow zoom */
  document.querySelectorAll('[data-slideshow]').forEach(function (hero) {
    const slides = Array.from(hero.querySelectorAll('.hero__slides img'));
    if (slides.length < 2) { slides[0] && slides[0].classList.add('is-active'); return; }
    const dotsWrap = hero.querySelector('.hero__dots');
    let i = 0, timer;
    const dots = slides.map(function (_, n) {
      if (!dotsWrap) return null;
      const d = document.createElement('button');
      d.type = 'button'; d.setAttribute('aria-label', 'Show photo ' + (n + 1));
      d.addEventListener('click', function () { go(n); restart(); });
      dotsWrap.appendChild(d); return d;
    });
    function go(n) {
      slides[i].classList.remove('is-active'); dots[i] && dots[i].classList.remove('is-active');
      i = (n + slides.length) % slides.length;
      slides[i].classList.add('is-active'); dots[i] && dots[i].classList.add('is-active');
    }
    function restart() { clearInterval(timer); if (!reduce) timer = setInterval(function () { go(i + 1); }, 5500); }
    slides[0].classList.add('is-active'); dots[0] && dots[0].classList.add('is-active');
    restart();
  });

  /* Reveal on scroll */
  const io = 'IntersectionObserver' in window ? new IntersectionObserver(function (entries) {
    entries.forEach(function (e) { if (e.isIntersecting) { e.target.classList.add('is-in'); io.unobserve(e.target); } });
  }, { rootMargin: '0px 0px -8% 0px', threshold: 0.08 }) : null;
  document.querySelectorAll('.reveal').forEach(function (el) { io ? io.observe(el) : el.classList.add('is-in'); });

  /* Gallery: gentle parallax on photos */
  const gal = document.querySelector('.gallery');
  if (gal && !reduce) {
    const imgs = Array.from(gal.querySelectorAll('.gallery__row img'));
    const tick = function () {
      const vh = window.innerHeight;
      imgs.forEach(function (img, n) {
        const r = img.getBoundingClientRect();
        const p = (r.top + r.height / 2 - vh / 2) / vh; // -1..1 around center
        img.style.setProperty('--py', (p * (n % 2 ? -28 : 28)).toFixed(1) + 'px');
      });
    };
    window.addEventListener('scroll', function () { requestAnimationFrame(tick); }, { passive: true });
    tick();
  }

  /* Marquee: duplicate track content for seamless loop */
  document.querySelectorAll('.marquee__track').forEach(function (t) {
    t.querySelectorAll('img').forEach(function (img) { img.loading = 'eager'; }); // off-screen copies must not pop in blank
    t.innerHTML += t.innerHTML;
  });

  /* Click-to-load YouTube (keeps page light) */
  document.querySelectorAll('[data-youtube]').forEach(function (box) {
    const btn = box.querySelector('.video__play');
    if (!btn) return;
    btn.addEventListener('click', function () {
      const src = box.getAttribute('data-youtube');
      box.innerHTML = '<iframe src="' + src + (src.indexOf('?') > -1 ? '&' : '?') + 'autoplay=1" title="YouTube video" allow="autoplay; encrypted-media; picture-in-picture" allowfullscreen></iframe>';
    });
  });

  /* Forms: one intake contract for every form on the site (docs/WEBSITE-BACKEND.md).
     POST {apiBase}/api/v1/public/lfc/forms/{form}  JSON in, {"ok": true, "message": "..."} out.
     With no apiBase set (assets/js/config.js) the forms stay in mock-up mode and send nothing. */
  const cfg = window.LFC_CONFIG || {};
  const apiBase = String(cfg.apiBase || '').replace(/\/+$/, '');
  const contactEmail = cfg.contactEmail || 'admin@lakelandfamilychurch.com';
  document.querySelectorAll('form[data-form]').forEach(function (f) {
    const btn = f.querySelector('[type=submit]');
    const status = f.querySelector('.form__status');
    const label = btn ? btn.textContent.trim() : '';
    function setButton(text, disabled) {
      if (!btn) return;
      const span = btn.querySelector('.btn__label');
      if (span) { span.textContent = text; span.setAttribute('data-label', text); } else btn.textContent = text;
      btn.setAttribute('aria-label', text);
      btn.disabled = disabled;
    }
    function show(kind, text) {
      if (!status) return;
      status.hidden = false; status.textContent = text;
      status.className = 'form__status full form__status--' + kind;
    }
    function done(text) {
      setButton('Sent', true);
      f.querySelectorAll('input, textarea').forEach(function (el) { el.readOnly = true; });
      show('ok', text);
    }
    f.addEventListener('submit', function (e) {
      e.preventDefault();
      if (btn && btn.disabled) return;
      const fd = new FormData(f);
      const val = function (k) { return String(fd.get(k) || '').trim(); };
      const thanks = 'Thank you! We got your message.';
      /* Honeypot: people never see this field. A bot that fills it gets a quiet "thanks". */
      if (val('website')) { done(thanks); return; }
      if (!apiBase) {
        show('ok', 'Thank you for trying the form. This was a test; your message was not sent or saved.');
        f.reset();
        return;
      }
      const payload = {
        form: f.getAttribute('data-form'),
        first_name: val('first_name'), last_name: val('last_name'),
        phone: val('phone'), email: val('email'), message: val('message'),
        page: location.pathname
      };
      setButton('Sending…', true);
      if (status) status.hidden = true;
      const ctl = 'AbortController' in window ? new AbortController() : null;
      const timer = setTimeout(function () { ctl && ctl.abort(); }, 10000);
      fetch(apiBase + '/api/v1/public/lfc/forms/' + encodeURIComponent(payload.form), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload), signal: ctl ? ctl.signal : undefined
      }).then(function (res) {
        return res.json().catch(function () { return null; }).then(function (body) {
          /* Only a real {"ok": true} counts. A 200 with an HTML page is a failure. */
          if (!res.ok || !body || body.ok !== true) throw new Error('not accepted');
          done(body.message || thanks);
        });
      }).catch(function () {
        setButton(label, false);
        show('err', 'Sorry, that did not go through. Please email ' + contactEmail + ' and we will get right back to you.');
      }).then(function () { clearTimeout(timer); });
    });
  });

  /* Make transitions to live giving/registration explicit. */
  document.querySelectorAll('a[href*="breezechms.com"]').forEach(function (a) {
    a.addEventListener('click', function (event) {
      if (!window.confirm('You are leaving the demo for the church’s LIVE giving or registration service. Any submission there is real. Continue?')) event.preventDefault();
    });
  });
  /* Footer year */
  document.querySelectorAll('[data-year]').forEach(function (el) { el.textContent = new Date().getFullYear(); });
})();
