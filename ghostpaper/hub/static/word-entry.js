async function enableWordEntry() {
  const form = document.getElementById("unlock");
  const field = document.getElementById("release-field");
  const textarea = form.elements.release;
  const pins = [form.elements.first, form.elements.second];
  const submit = form.querySelector('button[type="submit"]');
  const readiness = document.getElementById("unlock-readiness");

  function updateReadiness(releaseMissing) {
    const enteredPins = pins.filter((pin) => pin.value.trim()).length;
    const missing = [];
    if (releaseMissing) missing.push(releaseMissing);
    if (enteredPins < 2) missing.push(enteredPins === 0 ? "both PINs" : "one more PIN");
    submit.disabled = submit.hasAttribute("aria-busy") || missing.length > 0;
    readiness.textContent = missing.length ? `Waiting for ${missing.join(" and ")}.` : "Ready to unlock.";
  }

  let messageMode = true;
  const missingMessage = () => textarea.value.trim() ? "" : "the release message";
  let refresh = () => updateReadiness(missingMessage());
  form.addEventListener("input", () => refresh());
  refresh();

  let wordList;
  try {
    const response = await fetch("/words.txt");
    if (!response.ok) return;
    wordList = (await response.text()).trim().split(/\s+/);
    if (wordList.length !== 2048) return;
  } catch {
    return;
  }

  const guided = document.getElementById("guided-entry");
  const slots = document.getElementById("word-slots");
  const tiles = [...slots.querySelectorAll("button")];
  const inputRow = document.getElementById("word-input");
  const input = document.getElementById("release-word");
  const feedback = document.getElementById("word-feedback");
  const mode = document.getElementById("release-mode");
  const exactWords = new Set(wordList);
  const words = Array(tiles.length).fill("");
  let position = 0;
  let editing = false;
  let pastedMessage = textarea.value;

  function resolve(token, slot) {
    const word = token.toLowerCase();
    if (exactWords.has(word)) return { word };
    if (!/^[a-z]+$/.test(word)) {
      return { error: `Word ${slot + 1}: “${token}” is unknown. Ask the desk to spell it.` };
    }
    if (word.length < 3) {
      return { error: `Word ${slot + 1}: enter a list word or at least three letters of its prefix.` };
    }
    const matches = wordList.filter((candidate) => candidate.startsWith(word));
    if (matches.length === 1) return { word: matches[0] };
    if (matches.length > 1) {
      return { error: `Word ${slot + 1}: “${token}” could be ${matches.join(", ")}. Type another letter.` };
    }
    return { error: `Word ${slot + 1}: “${token}” is unknown. Ask the desk to spell it.` };
  }

  function draw(note, invalid = false) {
    refresh();
    const complete = position === -1 && !editing;
    input.placeholder = complete ? "All 17 entered" : `Word ${position + 1}`;
    feedback.textContent = note ?? (complete ? "Read the words back to the desk, group by group." : "");
    feedback.classList.toggle("word-error", invalid);
    tiles.forEach((tile, index) => {
      tile.querySelector(".slot-word").textContent = words[index];
      tile.classList.toggle("filled", Boolean(words[index]));
      if (index === position) tile.setAttribute("aria-current", "step");
      else tile.removeAttribute("aria-current");
      tile.setAttribute("aria-label", `Word ${index + 1}, ${words[index] || "empty"}`);
    });
  }

  function pick(index, draft) {
    position = index;
    editing = true;
    input.value = draft;
    draw(`Retype word ${index + 1}, then press Space or Enter.`);
    input.focus();
    input.select();
  }

  function enter(token) {
    if (!token) return;
    if (position === -1) {
      input.value = "";
      draw("Select a slot to replace its word.");
      return;
    }
    const result = resolve(token, position);
    if (result.error) {
      draw(result.error, true);
      return;
    }
    words[position] = result.word;
    position = words.indexOf("");
    editing = false;
    input.value = "";
    draw();
  }

  refresh = () => {
    if (messageMode) {
      updateReadiness(missingMessage());
      return;
    }
    textarea.value = words.join(" ");
    const remaining = words.filter((word) => !word).length;
    let missing = "";
    if (remaining) missing = `${remaining} more word${remaining === 1 ? "" : "s"}`;
    else if (editing || input.value.trim()) missing = "the word edit to finish";
    updateReadiness(missing);
  };

  function setMode(useMessage) {
    messageMode = useMessage;
    slots.hidden = inputRow.hidden = useMessage;
    field.hidden = !useMessage;
    if (useMessage) textarea.value = pastedMessage;
    mode.textContent = useMessage ? "Type the 17 words instead" : "Paste the release message instead";
    mode.setAttribute("aria-expanded", String(useMessage));
    draw();
  }

  tiles.forEach((tile, index) => tile.addEventListener("click", () => pick(index, words[index])));
  input.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === " " || event.key === "Enter") {
      event.preventDefault();
      enter(input.value.trim());
    } else if (event.key === "Backspace" && !input.value) {
      const last = words.findLastIndex(Boolean);
      if (last === -1) return;
      event.preventDefault();
      const draft = words[last];
      words[last] = "";
      pick(last, draft);
    }
  });
  input.addEventListener("paste", (event) => {
    const tokens = event.clipboardData.getData("text").trim().split(/\s+/);
    if (tokens.length < 2) return;
    event.preventDefault();
    const start = tokens.length === words.length ? 0 : position;
    if (start === -1 || start + tokens.length > words.length) {
      draw("These words do not fit in the remaining slots. Select the first slot to replace.", true);
      return;
    }
    let firstError;
    tokens.forEach((token, index) => {
      const slot = start + index;
      const result = resolve(token, slot);
      words[slot] = result.word ?? "";
      if (result.error && !firstError) firstError = { slot, token, message: result.error };
    });
    position = firstError?.slot ?? words.indexOf("");
    editing = false;
    input.value = firstError?.token ?? "";
    draw(firstError?.message, Boolean(firstError));
  });

  mode.addEventListener("click", () => {
    if (messageMode) pastedMessage = textarea.value;
    setMode(!messageMode);
    (messageMode ? textarea : input).focus();
  });
  guided.hidden = false;
  setMode(Boolean(pastedMessage.trim()));
}

enableWordEntry();
