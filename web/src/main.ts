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
  mount(App, { target });
}
