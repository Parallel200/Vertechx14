const fileInput = document.querySelector("#question-file");

if (fileInput) {
  const form = fileInput.form;
  const error = document.querySelector("#upload-error");
  const button = form.querySelector("button");
  fileInput.disabled = false;

  form.addEventListener("submit", async (event) => {
    const file = fileInput.files[0];
    if (!file) return;

    event.preventDefault();
    error.textContent = "";
    if (file.size > Number(form.dataset.maxBytes)) {
      error.textContent = "Question file must be at most 2 MiB.";
      return;
    }
    const extension = file.name.match(/\.(csv|jsonl)$/i);
    if (!extension) {
      error.textContent = "Question file extension must be .csv or .jsonl.";
      return;
    }
    button.disabled = true;
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      const chunks = [];
      for (let i = 0; i < bytes.length; i += 8192) {
        chunks.push(String.fromCharCode(...bytes.subarray(i, i + 8192)));
      }
      form.elements.extension.value = extension[0].toLowerCase();
      form.elements.questions.value = btoa(chunks.join("")).replaceAll("+", "-").replaceAll("/", "_");
      form.submit();
    } catch {
      error.textContent = "The selected file could not be read.";
      button.disabled = false;
    }
  });
}
