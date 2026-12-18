// Timers in a worker are not paused with the tab, unlike animation frames.
setInterval(() => postMessage(0), 50);
