/* Day or night. This file is loaded in <head>, before the page is drawn, so the page never flashes the
   wrong colours. A choice made with the sun / moon button is kept in this browser; until someone makes one,
   the computer's own setting decides. Every button with the class "theme-toggle" switches it (style.css
   draws the moon or the sun on it). */
(() => {
  const KEY = 'aita-theme';
  const root = document.documentElement;
  const system = window.matchMedia('(prefers-color-scheme: dark)');

  function saved() {
    try {
      const value = localStorage.getItem(KEY);
      return value === 'dark' || value === 'light' ? value : null;
    } catch { return null; }   // storage blocked: just follow the computer
  }

  function apply(theme) {
    root.dataset.theme = theme;
    const text = theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode';
    document.querySelectorAll('.theme-toggle').forEach(button => {
      button.title = text;
      button.setAttribute('aria-label', text);
    });
  }

  apply(saved() || (system.matches ? 'dark' : 'light'));   // before the first paint (the buttons come later)
  document.addEventListener('DOMContentLoaded', () => apply(root.dataset.theme));

  document.addEventListener('click', event => {
    if (!event.target.closest('.theme-toggle')) return;
    const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
    try { localStorage.setItem(KEY, next); } catch { /* still switches, just isn't remembered */ }
    apply(next);
  });
  // the computer switched (e.g. at sunset) and no choice was made here: follow it
  system.addEventListener('change', event => { if (!saved()) apply(event.matches ? 'dark' : 'light'); });
  // a choice made in another tab of this site (say the admin page) applies here too
  window.addEventListener('storage', event => {
    if (event.key === KEY) apply(saved() || (system.matches ? 'dark' : 'light'));
  });
})();
