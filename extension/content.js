const isTopFrame = (() => {
  try {
    return window.top === window;
  } catch {
    return false;
  }
})();

if (isTopFrame) {
  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (message.type !== "GET_VIDEO_INFO") return false;
    sendResponse({
      url: VideoSites.canonicalize(location.href),
      title: document.title,
      platform: location.hostname,
    });
    return false;
  });
}

if (typeof module !== "undefined") module.exports = {isTopFrame};
