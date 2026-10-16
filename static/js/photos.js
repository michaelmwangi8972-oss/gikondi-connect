// Makes big camera photos small before they are uploaded.
// Only forms marked data-shrink-photos are touched. If anything goes wrong,
// the original photos are sent instead.
(function () {
  "use strict";
  var MAX_SIDE = 1600;
  var QUALITY = 0.85;

  function loadImage(file) {
    return new Promise(function (resolve, reject) {
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () { URL.revokeObjectURL(url); resolve(img); };
      img.onerror = function () { URL.revokeObjectURL(url); reject(new Error("load")); };
      img.src = url;
    });
  }

  async function shrink(file) {
    if (!/^image\/(jpeg|png|webp)$/.test(file.type)) return file;
    var img = await loadImage(file);
    var scale = Math.min(1, MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight));
    if (scale === 1 && file.size < 1.5 * 1024 * 1024) return file;
    var canvas = document.createElement("canvas");
    canvas.width = Math.round(img.naturalWidth * scale);
    canvas.height = Math.round(img.naturalHeight * scale);
    canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);
    var blob = await new Promise(function (resolve) {
      canvas.toBlob(resolve, "image/jpeg", QUALITY);
    });
    if (!blob || blob.size >= file.size) return file;
    return new File([blob], file.name.replace(/\.\w+$/, "") + ".jpg", { type: "image/jpeg" });
  }

  document.addEventListener("submit", async function (event) {
    var form = event.target;
    if (!form.matches || !form.matches("form[data-shrink-photos]")) return;
    if (form.dataset.shrunk === "done") return;
    var inputs = form.querySelectorAll('input[type="file"]');
    var hasFiles = Array.prototype.some.call(inputs, function (input) {
      return input.files && input.files.length;
    });
    if (!hasFiles) return;
    event.preventDefault();
    var button = form.querySelector('button[type="submit"]');
    if (button) { button.disabled = true; button.textContent = "Preparing photos…"; }
    try {
      for (var i = 0; i < inputs.length; i++) {
        var input = inputs[i];
        if (!input.files || !input.files.length) continue;
        var transfer = new DataTransfer();
        for (var j = 0; j < input.files.length; j++) {
          transfer.items.add(await shrink(input.files[j]));
        }
        input.files = transfer.files;
      }
    } catch (e) { /* send the originals */ }
    form.dataset.shrunk = "done";
    form.submit();
  }, true);
})();