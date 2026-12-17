// Applies the saved theme before the page draws, so it never flashes the wrong colours.
(function () { var t = localStorage.getItem("pp-theme"); if (t === "dark" || t === "light") document.documentElement.dataset.theme = t; })();
