import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import SiteAccessGate from './components/SiteAccessGate';
import { initRunOrigin } from './services/runOrigin';
import { syncDocumentBrand } from './utils/brandMode';

// ?origin=engineering marks this browser's runs as ours, before anything can start one.
initRunOrigin();
syncDocumentBrand();

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <SiteAccessGate>{onLock => <App onLock={onLock} />}</SiteAccessGate>
  </React.StrictMode>,
);
