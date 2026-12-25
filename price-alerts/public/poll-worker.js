// Page timers slow down after this tab sits in the background. A worker timer does not.
setInterval(() => {
  postMessage("tick");
}, 2000);
