import { render } from "preact";
import { App } from "./App";
import { initAnalytics } from "./analytics";
import { captureServerPage } from "./seo/head";
import "./styles-base.css";
import "./app.css";
import "./map.css";
import "./stage19.css";
import "./data.css";
import "./solreport.css";
import "./keys.css";

initAnalytics();
const root = document.getElementById("app");
if (root) {
  // The server's text is replaced by the interface, in one task.
  captureServerPage(root);
  root.textContent = "";
  render(<App />, root);
}
