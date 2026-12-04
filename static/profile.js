'use strict';
/* "My page": the student's details, their homework and scores, what their questions have cost, and their password. */

const Profile = (() => {
  function main() { return $('#profile-main'); }

  function number(v) {
    return Number.isInteger(v) ? String(v) : String(Math.round(v * 100) / 100);
  }

  function dollars(v) {
    if (!v) return '$0';
    return `$${v >= 1 ? v.toFixed(2) : v >= 0.01 ? v.toFixed(3) : v.toFixed(4)}`;
  }

  function header(p) {
    return el('section', { class: 'card panel profile-head' },
      el('div', { class: 'avatar big' }, initials(p.name)),
      el('div', {},
        el('h1', {}, p.name),
        el('div', { class: 'muted' }, `${p.id_label}: ${p.student_no}`)));
  }

  function homework(p) {
    const rows = p.homework.map((h) => {
      let score;
      if (h.score) score = el('strong', {}, number(h.score.score) + (h.score.out_of ? ` / ${number(h.score.out_of)}` : ''));
      else score = el('span', { class: 'muted' }, h.released ? '—' : 'Not released yet');
      return el('tr', {},
        el('td', {}, h.title),
        el('td', {}, h.submitted
          ? `Submitted${h.submitted_at ? ` ${formatLocal(h.submitted_at)}` : ''}`
          : el('span', { class: 'muted' }, 'Not submitted')),
        el('td', {}, score),
        el('td', {}, el('button', { type: 'button', class: 'small ghost', onclick: () => window.openAssignment(h.id) },
          h.submitted ? 'My work & feedback' : 'Assignment')));
    });
    return el('section', { class: 'card panel' },
      el('h2', {}, 'My homework'),
      rows.length
        ? el('div', { class: 'table-wrap' }, el('table', { class: 'data' },
          el('thead', {}, el('tr', {}, ['Homework', 'Submission', 'Score', ''].map((t) => el('th', {}, t)))),
          el('tbody', {}, rows)))
        : el('p', { class: 'muted' }, 'Your TA hasn\'t posted any homework here yet.'),
      el('p', { class: 'muted small', style: 'margin:10px 0 0' },
        'Scores show up here once your TA releases the feedback. HuskyCT is the official record of your grades.'));
  }

  function usage(p) {
    return el('section', { class: 'card panel' },
      el('h2', {}, 'My spending'),
      el('p', { style: 'margin:0' }, 'So far you\'ve spent ', el('strong', {}, dollars(p.spent_usd)),
        '. Your TA is paying for you. You\'re welcome! 😄'));
  }

  function password(p) {
    const current = el('input', { type: 'password', autocomplete: 'current-password', required: true, maxlength: 200 });
    const next = el('input', { type: 'password', autocomplete: 'new-password', required: true, maxlength: 200 });
    const again = el('input', { type: 'password', autocomplete: 'new-password', required: true, maxlength: 200 });
    const message = el('p', { class: 'hidden', style: 'margin:0' });
    const say = (text, ok) => {
      message.textContent = text;
      message.className = ok ? 'ok-text' : 'error';
    };
    const form = el('form', { class: 'password-form' },
      el('label', {}, 'Current password', current),
      el('label', {}, 'New password (at least 8 characters)', next),
      el('label', {}, 'New password again', again),
      message,
      el('div', {}, el('button', { type: 'submit', class: 'primary' }, 'Change password')));
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      if (next.value !== again.value) return say('The two new passwords don\'t match.', false);
      try {
        await api('/api/password/change', { method: 'POST', body: { current_password: current.value, new_password: next.value } });
        form.reset();
        say('Password changed. You stay signed in here; anywhere else you were signed in has been signed out.', true);
      } catch (err) {
        if (err.status === 401) return logoutToLogin();
        say(err.message, false);
      }
    });
    return el('section', { class: 'card panel' },
      el('h2', {}, 'Password'),
      p.password_set_at ? el('div', { class: 'muted small', style: 'margin-bottom:10px' }, `Last set ${formatTime(p.password_set_at)}.`) : null,
      form);
  }

  async function show() {
    main().replaceChildren(el('div', { class: 'muted' }, 'Loading…'));
    let p;
    try {
      p = await api('/api/profile');
    } catch (err) {
      if (err.status === 401) return logoutToLogin();
      main().replaceChildren(el('p', { class: 'error' }, err.message));
      return;
    }
    main().replaceChildren(header(p), homework(p), usage(p), password(p));
    main().scrollTop = 0;
  }

  return { show };
})();
