// OPEN's admin login (issue #101, issue #466). The page takes no password
// itself: this script signs in through allauth's headless browser client,
// with the password and then a code from the authenticator app, or, in code
// mode, confirms a code for a signed-in session. When the server shows the
// passkey button (ADR 0158), a passkey signs in alone, replaces the code
// after the password, or confirms the session. When the server asks for a
// passkey only (data-passkey-only, #979), the code step is never shown, and
// an Account without a passkey is told how to add one. On success it opens
// the page the server chose (data-next, already checked to stay on this
// site). Messages are fixed text and never repeat what was typed.

const MESSAGES = {
  credentials: "The email or password is wrong.",
  code: "The code is wrong. Try the next code from your app.",
  verify: "Verify your email address first, from the email OPEN sent you.",
  passkey: "That passkey was not accepted here. Try another passkey, or use a code.",
  cancelled:
    "The passkey step did not finish. Try again, or use a code. A security key works here only once it has a PIN.",
  unsupported: "This browser cannot use passkeys here. Use a code instead.",
  throttled: "Too many attempts. Wait a few minutes, then try again.",
  failed: "Signing in did not work. Reload the page and try again.",
};

// Instead of the ones above when the admin takes only a passkey.
const PASSKEY_ONLY_MESSAGES = {
  passkey: "That passkey was not accepted here. Try another passkey.",
  cancelled:
    "The passkey step did not finish. Try again. A security key works here only once it has a PIN.",
  unsupported:
    "This browser cannot use passkeys here. Use another browser or device.",
  needed:
    "The admin needs a passkey, and this account has none. Add one in the OPEN app, then sign in here with it.",
};

const form = document.getElementById("open-admin-login");
const errorBox = document.getElementById("open-admin-error");
const codeRow = document.getElementById("open-admin-code-row");
const codeInput = document.getElementById("open-admin-code");
const submitRow = document.getElementById("open-admin-submit-row");
const submitButton = form.querySelector("input[type=submit]");
// Null when the server offers no passkey.
const passkeyRow = document.getElementById("open-admin-passkey-row");
const passkeyButton = document.getElementById("open-admin-passkey");

const base = form.dataset.base;
const next = form.dataset.next;
const passkeyOnly = form.dataset.passkeyOnly !== undefined;
let mode = form.dataset.mode;
// Where the keyboard focus goes when the running step ends. A disabled
// button takes no focus, and run() disables the buttons during a step.
let focusNext = null;

function cookie(name) {
  for (const part of document.cookie.split(";")) {
    const [key, ...rest] = part.trim().split("=");
    if (key === name) {
      return decodeURIComponent(rest.join("="));
    }
  }
  return "";
}

function csrfToken() {
  // The cookie holds the current token (a login rotates it); the form's
  // hidden field is the fallback.
  return (
    cookie(form.dataset.csrfCookie) ||
    form.querySelector("input[name=csrfmiddlewaretoken]").value
  );
}

function showError(key) {
  const messages = passkeyOnly
    ? { ...MESSAGES, ...PASSKEY_ONLY_MESSAGES }
    : MESSAGES;
  errorBox.textContent = messages[key];
  errorBox.hidden = false;
}

async function call(endpoint, options) {
  const response = await fetch(`${base}/${endpoint}`, {
    credentials: "same-origin",
    ...options,
  });
  let payload = {};
  try {
    payload = await response.json();
  } catch {
    payload = {};
  }
  return { status: response.status, payload };
}

function send(endpoint, body) {
  return call(endpoint, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-CSRFToken": csrfToken(),
    },
    body: JSON.stringify(body),
  });
}

function hasErrorCode(payload, code) {
  const errors = payload?.errors ?? [];
  return errors.some((error) => error.code === code);
}

function pendingFlow(payload) {
  const flows = payload?.data?.flows ?? [];
  const pending = flows.find((flow) => flow.is_pending);
  return pending ? pending.id : null;
}

function pendingTypes(payload) {
  const flows = payload?.data?.flows ?? [];
  return flows.find((flow) => flow.is_pending)?.types ?? [];
}

function showSecondStep(types) {
  const takesPasskey = passkeyButton !== null && types.includes("webauthn");
  if (passkeyOnly && !takesPasskey) {
    // No step here opens the admin: stay on the password step.
    showError("needed");
    return;
  }
  mode = "mfa";
  for (const id of [
    "open-admin-passkey-help",
    "open-admin-credentials",
    "open-admin-password-row",
  ]) {
    const row = document.getElementById(id);
    if (row) {
      row.hidden = true;
    }
  }
  const takesCode =
    !passkeyOnly &&
    (!takesPasskey ||
      types.includes("totp") ||
      types.includes("recovery_codes"));
  if (passkeyButton !== null) {
    passkeyRow.hidden = !takesPasskey;
    passkeyButton.value = "Use a passkey";
  }
  codeRow.hidden = !takesCode;
  codeInput.required = takesCode;
  submitRow.hidden = !takesCode;
  focusNext = takesCode ? codeInput : passkeyButton;
}

function done() {
  window.location.assign(next);
}

async function logIn() {
  const email = document.getElementById("open-admin-email").value;
  const password = document.getElementById("open-admin-password").value;
  const { status, payload } = await send("auth/login", { email, password });
  if (status === 200 || status === 409) {
    // Signed in (or already): the server decides what the session may see.
    done();
  } else if (status === 401 && pendingFlow(payload) === "mfa_authenticate") {
    showSecondStep(pendingTypes(payload));
  } else if (status === 401 && pendingFlow(payload) === "verify_email") {
    showError("verify");
  } else if (status === 400 && hasErrorCode(payload, "too_many_login_attempts")) {
    // allauth's lockout after failed attempts answers 400, like a wrong
    // password, with its own code. OPEN's login view turns it into a 429
    // (#100); this branch stays in case it does not.
    showError("throttled");
  } else if (status === 400) {
    showError("credentials");
  } else if (status === 429) {
    showError("throttled");
  } else {
    showError("failed");
  }
}

async function confirmCode(endpoint) {
  const code = codeInput.value.trim();
  const { status, payload } = await send(endpoint, { code });
  if (status === 200) {
    done();
  } else if (status === 400 && hasErrorCode(payload, "too_many_login_attempts")) {
    // allauth's lockout after failed codes answers 400, like a wrong
    // code, with its own code. OPEN's views turn it into a 429 (#100);
    // this branch stays in case they do not.
    showError("throttled");
  } else if (status === 400) {
    codeInput.value = "";
    showError("code");
  } else if (status === 429) {
    showError("throttled");
  } else {
    showError("failed");
  }
}

// The base64url text allauth sends and takes, by hand: older browsers have
// no JSON helpers for WebAuthn, and some password managers break them.
function bytesFrom(text) {
  const base64 = text.replaceAll("-", "+").replaceAll("_", "/");
  return Uint8Array.from(atob(base64), (char) => char.charCodeAt(0));
}

function textFrom(buffer) {
  const binary = Array.from(new Uint8Array(buffer), (byte) =>
    String.fromCharCode(byte),
  ).join("");
  return btoa(binary)
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replaceAll("=", "");
}

// Ask the browser for a passkey. Null when the player or the browser ended
// the step: cancelled, timed out, no passkey, or no user verification, which
// browsers do not tell apart.
async function askForPasskey(publicKey) {
  const options = { ...publicKey, challenge: bytesFrom(publicKey.challenge) };
  if (publicKey.allowCredentials) {
    options.allowCredentials = publicKey.allowCredentials.map((allowed) => ({
      ...allowed,
      id: bytesFrom(allowed.id),
    }));
  }
  let credential;
  try {
    credential = await navigator.credentials.get({ publicKey: options });
  } catch (error) {
    if (error.name === "NotAllowedError" || error.name === "AbortError") {
      return null;
    }
    throw error;
  }
  if (credential === null) {
    return null;
  }
  const { clientDataJSON, authenticatorData, signature, userHandle } =
    credential.response;
  const response = {
    clientDataJSON: textFrom(clientDataJSON),
    authenticatorData: textFrom(authenticatorData),
    signature: textFrom(signature),
    // Null, never "", when the authenticator gives none.
    userHandle: userHandle?.byteLength ? textFrom(userHandle) : null,
  };
  const id = textFrom(credential.rawId);
  return {
    id,
    rawId: id,
    type: "public-key",
    response,
    clientExtensionResults: {},
  };
}

async function confirmPasskey(endpoint) {
  if (!window.PublicKeyCredential || !navigator.credentials) {
    showError("unsupported");
    return;
  }
  const asked = await call(endpoint, { method: "GET" });
  if (asked.status === 429) {
    showError("throttled");
    return;
  }
  if (asked.status !== 200) {
    showError("failed");
    return;
  }
  const credential = await askForPasskey(
    asked.payload.data.request_options.publicKey,
  );
  if (credential === null) {
    showError("cancelled");
    return;
  }
  const { status, payload } = await send(endpoint, { credential });
  if (status === 200) {
    done();
  } else if (status === 401 && pendingFlow(payload) === "verify_email") {
    showError("verify");
  } else if (status === 400 && hasErrorCode(payload, "too_many_login_attempts")) {
    // As for a code: OPEN's views turn this into a 429.
    showError("throttled");
  } else if (status === 400) {
    showError("passkey");
  } else if (status === 429) {
    showError("throttled");
  } else {
    showError("failed");
  }
}

// Run one step at a time, with its error or none on the page.
async function run(step) {
  errorBox.hidden = true;
  focusNext = null;
  const held = document.activeElement;
  const buttons = [submitButton, passkeyButton].filter(Boolean);
  for (const button of buttons) {
    button.disabled = true;
  }
  try {
    await step();
  } catch {
    showError("failed");
  } finally {
    for (const button of buttons) {
      button.disabled = false;
    }
    if (focusNext !== null) {
      focusNext.focus();
    } else if (document.activeElement === document.body) {
      // The pressed button lost the focus when it was disabled.
      held.focus();
    }
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  if (submitRow.hidden) {
    // Only the passkey button is offered.
    return;
  }
  run(async () => {
    if (mode === "login") {
      await logIn();
    } else if (mode === "mfa") {
      await confirmCode("auth/2fa/authenticate");
    } else {
      await confirmCode("auth/2fa/reauthenticate");
    }
  });
});

passkeyButton?.addEventListener("click", () => {
  run(async () => {
    if (mode === "login") {
      await confirmPasskey("auth/webauthn/login");
    } else if (mode === "mfa") {
      await confirmPasskey("auth/webauthn/authenticate");
    } else {
      await confirmPasskey("auth/webauthn/reauthenticate");
    }
  });
});
