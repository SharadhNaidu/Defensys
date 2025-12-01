document.addEventListener("DOMContentLoaded", () => {
  const blocks = document.querySelectorAll("[data-camera-block]");
  blocks.forEach((block) => initCameraBlock(block));
});

async function initCameraBlock(block) {
  const video = block.querySelector("video");
  const canvas = block.querySelector("canvas");
  const captureBtn = block.querySelector('[data-action="capture"]');
  const clearBtn = block.querySelector('[data-action="clear"]');
  const hiddenInput = block.querySelector('input[name="captured_image"]');
  let stream;

  async function startStream() {
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
      video.srcObject = stream;
    } catch (err) {
      console.error("Camera error", err);
      block.querySelector(".hint").textContent = "Camera unavailable. Use file upload instead.";
    }
  }

  function captureFrame() {
    if (!stream) {
      return;
    }
    const ctx = canvas.getContext("2d");
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    const dataUrl = canvas.toDataURL("image/jpeg", 0.92);
    hiddenInput.value = dataUrl;
    canvas.style.display = "block";
  }

  function clearCapture() {
    hiddenInput.value = "";
    canvas.style.display = "none";
  }

  captureBtn?.addEventListener("click", (event) => {
    event.preventDefault();
    captureFrame();
  });

  clearBtn?.addEventListener("click", (event) => {
    event.preventDefault();
    clearCapture();
  });

  startStream();
}
