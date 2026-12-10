const defaultTask = document.querySelector(".task-nav .default-task");
const taskLinks = [...document.querySelectorAll(".task-nav a")].filter((link) => link.hash);

function updateCurrentTask() {
  const current = taskLinks.find((link) => link.hash === location.hash) || defaultTask;
  defaultTask?.classList.remove("default-task");
  for (const link of taskLinks) {
    if (link === current) link.setAttribute("aria-current", "location");
    else link.removeAttribute("aria-current");
  }
}

window.addEventListener("hashchange", updateCurrentTask);
updateCurrentTask();
