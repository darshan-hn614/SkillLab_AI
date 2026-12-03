document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll('form[method="post"]').forEach((form) => {
    form.addEventListener("submit", () => {
      const submitButton = form.querySelector('button[type="submit"]:not(:disabled)');
      if (!(submitButton instanceof HTMLButtonElement)) return;

      submitButton.disabled = true;
      submitButton.setAttribute("aria-busy", "true");

      const spinner = document.createElement("span");
      spinner.className = "loading-spinner";
      spinner.setAttribute("aria-hidden", "true");
      submitButton.prepend(spinner);

      const status = document.createElement("span");
      status.className = "sr-only";
      status.setAttribute("role", "status");
      status.setAttribute("aria-live", "polite");
      status.textContent =
        form.dataset.loadingMessage || "Submitting. Please wait.";
      form.append(status);
    });
  });

  document.querySelectorAll("[data-open-dialog]").forEach((button) => {
    button.addEventListener("click", () => {
      const dialog = document.getElementById(button.dataset.openDialog);
      if (dialog instanceof HTMLDialogElement) dialog.showModal();
    });
  });

  document.querySelectorAll("[data-close-dialog]").forEach((button) => {
    button.addEventListener("click", () => button.closest("dialog")?.close());
  });

  document.querySelectorAll(".action-dialog").forEach((dialog) => {
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) dialog.close();
    });
  });

  const visitDate = document.querySelector("#visit-date");
  const requestDate = document.querySelector("#request-preferred-date");
  if (visitDate instanceof HTMLInputElement) {
    const now = new Date();
    const month = String(now.getMonth() + 1).padStart(2, "0");
    const day = String(now.getDate()).padStart(2, "0");
    visitDate.min = `${now.getFullYear()}-${month}-${day}`;
    if (requestDate instanceof HTMLInputElement) requestDate.min = visitDate.min;
  }
});
