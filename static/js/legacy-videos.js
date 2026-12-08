(function () {
  "use strict";
  document.querySelectorAll("[data-video-id]").forEach(function (container) {
    var button = container.querySelector("[data-load-video]");
    if (!button || !/^[A-Za-z0-9_-]{11}$/.test(container.dataset.videoId)) return;
    button.addEventListener("click", function () {
      var player = document.createElement("iframe");
      player.src = "https://www.youtube-nocookie.com/embed/" + container.dataset.videoId;
      player.title = button.textContent.trim();
      player.allow = "encrypted-media; picture-in-picture; fullscreen";
      player.allowFullscreen = true;
      player.referrerPolicy = "strict-origin-when-cross-origin";
      container.insertBefore(player, button);
      button.remove();
    }, { once: true });
  });
}());
