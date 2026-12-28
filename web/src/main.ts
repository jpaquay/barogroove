import './styles/tokens.css';
import { mount } from 'svelte';
import App from './App.svelte';

const GOOGLE_FONTS_HREF =
  'https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;700&family=Space+Grotesk:wght@400;500;600;700&display=swap';

function loadGoogleFontsAsync(): void {
  if (typeof document === 'undefined' || !document.head) return;
  if (document.querySelector(`link[rel="stylesheet"][href="${GOOGLE_FONTS_HREF}"]`)) return;
  const link = document.createElement('link');
  link.rel = 'stylesheet';
  link.href = GOOGLE_FONTS_HREF;
  document.head.appendChild(link);
}

if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  });
}

const target = document.getElementById('app');
if (target) {
  // Svelte 5 mount() appends without clearing inline boot fallback markup.
  target.replaceChildren();
  mount(App, { target });
  loadGoogleFontsAsync();
}
