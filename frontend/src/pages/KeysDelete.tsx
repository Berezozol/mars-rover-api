import { useEffect, useRef, useState } from "preact/hooks";
import { ApiError, keysApi } from "../api/client";
import { DelayedNote, Honeypot, KeyError, MailStatus } from "../components/KeyParts";
import { PowCancelled, sendWithPow, usePow } from "../lib/hooks";
import { clearLinkFlag, takeLinkFlag, takeToken, useNoReferrer } from "../lib/keys";
import { Link } from "../router";
import { useHead } from "../seo/head";

const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const EMAIL_HELP = "Enter a valid address: one “@”, no spaces, a domain with a dot.";
const EMAIL_EMPTY = "Enter your email address.";

type Phase =
  | { name: "form"; error?: unknown; fieldError?: string }
  | { name: "preparing" }
  | { name: "sending" }
  | { name: "sent"; delayed: boolean; to: string }
  | { name: "checking" }
  | { name: "confirm"; error?: unknown }
  | { name: "deleting" }
  | { name: "done" }
  | { name: "invalid" };

/**
 * `/keys/delete`: ask for a deletion link by email, or (opened from that link, `#token=...`) confirm
 * the deletion with a button. The token leaves the address at once; nothing is sent until the press.
 */
export function KeysDelete() {
  useHead({});
  useNoReferrer();
  const [link] = useState(() => {
    const hadHash = window.location.hash.length > 1;
    // No hash, but the link was opened in this tab before: the page was reloaded.
    const reloaded = !hadHash && takeLinkFlag();
    const t = takeToken();
    return { token: hadHash ? (t ?? "") : null, reloaded };
  });
  const token = link.token;
  const [email, setEmail] = useState("");
  const [trap, setTrap] = useState("");
  const pow = usePow();
  // Bumped by "Cancel": a request that is still waiting for its task then does nothing.
  const run = useRef(0);
  const [phase, setPhase] = useState<Phase>(() =>
    token === null ? { name: "form" } : token ? { name: "checking" } : { name: "invalid" },
  );
  const headRef = useRef<HTMLHeadingElement & HTMLDivElement>(null);
  const emailRef = useRef<HTMLInputElement>(null);
  const name = phase.name;
  const fieldError = phase.name === "form" ? phase.fieldError : undefined;
  const formError = phase.name === "form" ? phase.error : undefined;
  const confirmError = phase.name === "confirm" ? phase.error : undefined;
  const errRef = useRef<HTMLDivElement>(null);
  // The masked address of the account the link deletes (from `deletion-preview`), if it was got.
  const [masked, setMasked] = useState<string | null>(null);
  const [previewFailed, setPreviewFailed] = useState(false);

  // Before the button: ask whose data the link deletes (the token goes in the body, never the address).
  useEffect(() => {
    if (!token) return;
    let live = true;
    keysApi
      .previewDeletion(token)
      .then((res) => {
        if (!live) return;
        setMasked(typeof res.email_masked === "string" ? res.email_masked : null);
        setPhase({ name: "confirm" });
      })
      .catch((err) => {
        if (!live) return;
        if (err instanceof ApiError && (err.status === 400 || err.status === 422)) {
          clearLinkFlag();
          setPhase({ name: "invalid" });
        } else {
          setPreviewFailed(true);
          setPhase({ name: "confirm" });
        }
      });
    return () => {
      live = false;
    };
  }, [token]);

  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    if (name === "sent" || name === "confirm" || name === "done" || name === "invalid") {
      headRef.current?.focus();
    } else if (name === "form" && (fieldError || refocus.current)) {
      refocus.current = false;
      emailRef.current?.focus();
    }
  }, [name, fieldError]);

  // A failed request: the focus goes to the message (the button was disabled meanwhile).
  useEffect(() => {
    if (formError !== undefined || confirmError !== undefined) errRef.current?.focus();
  }, [formError, confirmError]);

  const submit = async (e?: Event) => {
    e?.preventDefault();
    if (phase.name === "sending" || phase.name === "preparing") return;
    const value = email.trim();
    if (!EMAIL.test(value)) {
      setPhase({ name: "form", fieldError: value ? EMAIL_HELP : EMAIL_EMPTY });
      return;
    }
    const mine = ++run.current;
    try {
      const res = await sendWithPow(pow, (p) => keysApi.requestDeletion(value, p, trap), {
        live: () => run.current === mine,
        onPreparing: () => setPhase({ name: "preparing" }),
        onSending: () => setPhase({ name: "sending" }),
      });
      setPhase({ name: "sent", delayed: res.mail_delayed === true, to: value });
    } catch (err) {
      if (err instanceof PowCancelled) return;
      if (err instanceof ApiError && err.status === 422) {
        setPhase({ name: "form", fieldError: EMAIL_HELP });
      } else {
        setPhase({ name: "form", error: err });
      }
    }
  };

  const confirm = async () => {
    if (!token || phase.name === "deleting") return;
    setPhase({ name: "deleting" });
    try {
      await keysApi.confirmDeletion(token);
      clearLinkFlag();
      setPhase({ name: "done" });
    } catch (err) {
      if (err instanceof ApiError && (err.status === 400 || err.status === 422)) {
        clearLinkFlag();
        setPhase({ name: "invalid" });
      } else {
        setPhase({ name: "confirm", error: err });
      }
    }
  };

  const sending = phase.name === "sending";
  const busy = sending || phase.name === "preparing";
  const refocus = useRef(false);
  const cancel = () => {
    run.current++;
    refocus.current = true;
    setPhase({ name: "form" });
  };
  const retryable =
    phase.name === "form" &&
    phase.error instanceof ApiError &&
    phase.error.code === "invalid_challenge";
  const deleting = phase.name === "deleting";

  return (
    <div class="key-page narrow">
      <h1>Delete my data</h1>

      {(phase.name === "form" || busy) && (
        <section class="card panel" aria-labelledby="form-title">
          <h2 id="form-title">Delete by email</h2>
          <p class="small muted">
            Use this if you no longer have your key. Have it? Delete in{" "}
            <Link href="/keys/manage">My keys</Link>. We email you a link; on the page it opens you
            confirm the deletion. It removes your email, keys and usage counters.
          </p>
          {link.reloaded && (
            <p class="small" role="status">
              Your link is still valid — open it again from the email.
            </p>
          )}
          {phase.name === "form" && phase.error !== undefined && (
            <div style={{ marginBottom: "var(--s4)" }}>
              <KeyError
                error={phase.error}
                action="deletion"
                innerRef={errRef}
                actions={
                  retryable ? (
                    <p>
                      <button class="btn" type="button" onClick={() => submit()}>
                        Try again
                      </button>
                    </p>
                  ) : undefined
                }
              />
            </div>
          )}
          <form class="stack" noValidate onSubmit={submit}>
            <div class="field">
              <label for="email" class="plain">
                <strong>Email address</strong>
              </label>
              <input
                id="email"
                ref={emailRef}
                name="email"
                type="email"
                inputMode="email"
                autocomplete="email"
                spellcheck={false}
                maxLength={254}
                placeholder="user@example.org"
                disabled={busy}
                value={email}
                aria-invalid={fieldError ? "true" : undefined}
                aria-describedby={fieldError ? "email-hint email-err" : "email-hint"}
                onInput={(ev) => {
                  setEmail((ev.currentTarget as HTMLInputElement).value);
                  pow.start();
                }}
              />
              <span id="email-hint" class="hint">
                The address you used to get your key.
              </span>
              {fieldError && (
                <span id="email-err" class="field-err">
                  {fieldError}
                </span>
              )}
            </div>
            <Honeypot value={trap} onInput={setTrap} />
            <button class="btn btn-primary btn-lg btn-block" type="submit" disabled={busy}>
              {sending ? "Sending…" : "Email me a deletion link"}
            </button>
            <MailStatus
              step={sending ? "sending" : busy ? "preparing" : "idle"}
              slow={pow.state.slow}
              onCancel={cancel}
            />
          </form>
        </section>
      )}

      {phase.name === "sent" && (
        <section class="card panel" aria-labelledby="sent-title">
          <div class="alert alert-ok" style={{ marginBottom: "var(--s4)" }}>
            <div>
              <div class="alert-title" id="sent-title" tabIndex={-1} ref={headRef}>
                Check your mail
              </div>
              <p>
                If {phase.to} has an account, a message with a deletion link is on its way. The link
                works once, for 60 minutes. If there is no account, nothing is stored and no message
                is sent; we show the same answer either way.
              </p>
            </div>
          </div>
          {phase.delayed && (
            <div style={{ marginBottom: "var(--s4)" }}>
              <DelayedNote />
            </div>
          )}
          <p class="small muted">
            <button class="linklike" type="button" onClick={() => setPhase({ name: "form" })}>
              Use another address
            </button>
          </p>
        </section>
      )}

      {phase.name === "checking" && (
        <section class="card panel stack" aria-busy="true" aria-labelledby="chk-title">
          <h2 id="chk-title">Delete my data</h2>
          <p class="small muted" role="status">
            Checking the link…
          </p>
          <button class="btn btn-danger btn-lg" type="button" disabled>
            Yes, delete my data
          </button>
        </section>
      )}

      {(phase.name === "confirm" || deleting) && (
        <section class="card panel stack" aria-labelledby="c-title">
          <h2 id="c-title" tabIndex={-1} ref={headRef}>
            Delete your data?
          </h2>
          {masked && (
            <p data-testid="deletion-mask">
              This link will delete the account <strong>{masked}</strong>: its email, keys and usage
              counters.
            </p>
          )}
          {previewFailed && <p class="small muted">Couldn't check the address for this link.</p>}
          <p>
            This removes your email address, all your API keys and your usage counters for good.
            Scripts that use your keys will start getting <code>401 invalid_api_key</code>. The API
            itself keeps working without a key.
          </p>
          <p>
            <strong>This cannot be undone.</strong>
          </p>
          {phase.name === "confirm" && phase.error !== undefined && (
            <KeyError error={phase.error} action="deletion" innerRef={errRef} />
          )}
          <div class="btn-pair">
            <Link class="btn btn-lg" href="/">
              No, keep everything
            </Link>
            <button
              class="btn btn-danger btn-lg"
              type="button"
              disabled={deleting}
              onClick={confirm}
            >
              {deleting ? "Deleting…" : "Yes, delete my data"}
            </button>
          </div>
          <p class="xsmall muted" role="status">
            {deleting ? "Deleting…" : ""}
          </p>
        </section>
      )}

      {phase.name === "done" && (
        <section class="card panel stack" aria-labelledby="done-title">
          <div class="alert alert-ok">
            <div>
              <div class="alert-title" id="done-title" tabIndex={-1} ref={headRef}>
                Your data has been deleted
              </div>
              <p class="small">
                Your email address, keys and usage counters are gone. You can get a new key at any
                time.
              </p>
            </div>
          </div>
          <div class="row">
            <Link class="btn" href="/">
              Back to Sol Index
            </Link>
            <Link class="btn" href="/keys">
              Get an API key
            </Link>
          </div>
        </section>
      )}

      {phase.name === "invalid" && (
        <section class="card panel stack" aria-labelledby="invalid-title">
          <div class="alert alert-error" role="alert">
            <div>
              <div class="alert-title" id="invalid-title" tabIndex={-1} ref={headRef}>
                This link has expired or was already used
              </div>
              <p class="small">
                Links work once and for 60 minutes. If your data was already deleted, there is
                nothing more to do.
              </p>
            </div>
          </div>
          <button
            class="btn btn-primary btn-lg"
            type="button"
            onClick={() => setPhase({ name: "form" })}
          >
            Request a new link
          </button>
        </section>
      )}

      <p class="small muted" style={{ marginTop: "var(--s5)" }}>
        Prefer email? Reply to any message we sent you and we will delete your data by hand.
      </p>
    </div>
  );
}
