import './styles/tokens.css';
import { mount } from 'svelte';
import App from './App.svelte';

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
}
