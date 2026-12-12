/* Sunday visit details. Personal form entries never enter a shared URL. */
(function () {
  const planner = document.querySelector('[data-visit-planner]');
  if (!planner) return;
  const select = planner.querySelector('select');
  const status = planner.querySelector('.visit-share-status');
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', year:'numeric', month:'2-digit', day:'2-digit' }).formatToParts(new Date());
  const part = type => parts.find(p => p.type === type).value;
  const today = `${part('year')}-${part('month')}-${part('day')}`;
  const asDate = value => new Date(value + 'T12:00:00Z');
  const validSunday = value => /^\d{4}-\d{2}-\d{2}$/.test(value || '') && !isNaN(asDate(value)) && asDate(value).toISOString().slice(0,10) === value && asDate(value).getUTCDay() === 0;
  const label = value => asDate(value).toLocaleDateString('en-US', { timeZone:'UTC', weekday:'long', month:'long', day:'numeric', year:'numeric' });
  const dates = [];
  const next = asDate(today);
  next.setUTCDate(next.getUTCDate() + (7 - next.getUTCDay()) % 7);
  for (let i=0; i<8; i++) { dates.push(next.toISOString().slice(0,10)); next.setUTCDate(next.getUTCDate()+7); }
  const requested = new URL(location.href).searchParams.get('date');
  if (validSunday(requested) && !dates.includes(requested)) dates.push(requested);
  dates.sort().forEach(value => { const option = document.createElement('option'); option.value=value; option.textContent=label(value); select.append(option); });
  select.value = validSunday(requested) ? requested : dates[0];
  function visitURL() { const url = new URL('visit.html', location.href); url.searchParams.set('date',select.value); return url.href; }
  function update() {
    document.querySelector('#visit-summary').textContent = `${label(select.value)} · 10 AM Eastern${select.value < today ? ' · This date has passed' : ''}`;
    history.replaceState(null,'',visitURL());
    status.textContent='';
    planner.querySelector('.visit-copy').hidden=true;
  }
  select.addEventListener('change',update);
  update();
  async function copyLink() {
    try { await navigator.clipboard.writeText(visitURL()); status.textContent='Link copied. You can paste it into a text or email.'; }
    catch (_) { const field=planner.querySelector('.visit-copy'); field.hidden=false; field.querySelector('input').value=visitURL(); field.querySelector('input').select(); status.textContent='Copy the link below to share your visit.'; }
  }
  planner.querySelector('[data-share-visit]').addEventListener('click', async () => {
    if (!navigator.share) { await copyLink(); return; }
    try { await navigator.share({title:'Sunday at Lakeland Family Church',text:`Join me at Lakeland Family Church on ${label(select.value)} at 10 AM. 101 West Main Street, Suite 150, Lakeland, FL.`,url:visitURL()}); }
    catch (error) { if (error.name !== 'AbortError') await copyLink(); }
  });
  planner.querySelector('[data-calendar-visit]').addEventListener('click', () => {
    const date=select.value.replace(/-/g,'');
    const stamp=new Date().toISOString().replace(/[-:]/g,'').replace(/\.\d{3}/,'');
    const lines=['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//Lakeland Family Church//Sunday Visit//EN','CALSCALE:GREGORIAN','BEGIN:VTIMEZONE','TZID:America/New_York','BEGIN:DAYLIGHT','DTSTART:20070311T020000','RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU','TZOFFSETFROM:-0500','TZOFFSETTO:-0400','TZNAME:EDT','END:DAYLIGHT','BEGIN:STANDARD','DTSTART:20071104T020000','RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU','TZOFFSETFROM:-0400','TZOFFSETTO:-0500','TZNAME:EST','END:STANDARD','END:VTIMEZONE','BEGIN:VEVENT',`UID:lfc-sunday-${date}@lakelandfamilychurch.com`,`DTSTAMP:${stamp}`,`DTSTART;TZID=America/New_York:${date}T100000`,'SUMMARY:Sunday at Lakeland Family Church','LOCATION:101 West Main Street\\, Suite 150\\, Lakeland FL 33815','DESCRIPTION:Sunday worship at 10 AM Eastern.','URL:'+visitURL(),'END:VEVENT','END:VCALENDAR'];
    const url=URL.createObjectURL(new Blob([lines.join('\r\n')+'\r\n'],{type:'text/calendar;charset=utf-8'}));
    const a=document.createElement('a'); a.href=url; a.download=`lfc-visit-${select.value}.ics`; document.body.append(a); a.click(); a.remove(); setTimeout(()=>URL.revokeObjectURL(url),10000);
    status.textContent='Calendar file downloaded. Open it to save your visit.';
  });
})();
