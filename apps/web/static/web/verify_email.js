const params = new URLSearchParams(window.location.hash.slice(1));
const token = params.get("token");
if (token !== null) {
  window.history.replaceState(null, "", window.location.pathname);
  if (token.length <= 512) {
    document.getElementById("verification-token").value = token;
  }
}
