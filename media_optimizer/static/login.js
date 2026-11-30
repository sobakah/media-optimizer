// The login page of server mode with media-optimizer's own password (no proxy in
// front). The password goes as JSON, like every POST to media-optimizer; the answer
// sets the session cookie, and the page itself is at "/".
const form = document.getElementById('login');
const message = document.getElementById('message');

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  message.hidden = true;
  let response;
  try {
    response = await fetch('/api/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: document.getElementById('password').value }),
    });
  } catch {
    message.textContent = "media-optimizer doesn't answer.";
    message.hidden = false;
    return;
  }
  if (response.ok) {
    location.replace('/');
    return;
  }
  const answer = await response.json().catch(() => ({}));
  message.textContent = answer.error || `Logging in didn't work (${response.status}).`;
  message.hidden = false;
});
