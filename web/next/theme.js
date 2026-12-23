// 在画第一帧之前定好深浅色，避免闪一下。设置和旧网页共用
try { const t = localStorage.getItem('mashu.theme') || 'auto'; document.documentElement.dataset.theme = t === 'dark' || (t === 'auto' && matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light'; } catch { document.documentElement.dataset.theme = 'light'; }
