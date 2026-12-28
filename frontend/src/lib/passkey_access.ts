// Passkeys (WebAuthn) through the browser's own JSON helpers, no library:
// PublicKeyCredential.parseCreationOptionsFromJSON / parseRequestOptionsFromJSON and credential.toJSON()
// (https://developer.mozilla.org/en-US/docs/Web/API/PublicKeyCredential). The session is an HttpOnly cookie;
// nothing goes to localStorage.
import { describeError, fetchApiJson, findApiError, sessionHasEnded } from "@/lib/api_client"
import type {
  AccountDiscordWebhook,
  AccountMoneroWalletSettings,
  AccountPasskey,
  AccountSession,
  ChangedAccountWebhook,
  CreatedAccountAPIToken,
} from "@/lib/api_types"

export const usernamePattern = /^[A-Za-z0-9_]{3,20}$/

export function passkeysAreSupported(): boolean {
  return (
    typeof window.PublicKeyCredential === "function" &&
    typeof PublicKeyCredential.parseCreationOptionsFromJSON === "function" &&
    typeof PublicKeyCredential.parseRequestOptionsFromJSON === "function" &&
    window.isSecureContext
  )
}

// The signed-in session, or null signed out (`GET /sessions/current` answers null rather than 401).
export async function readCurrentAccountSession(): Promise<AccountSession | null> {
  try {
    return await fetchApiJson<AccountSession | null>("/api/v1/sessions/current")
  } catch (sessionError) {
    if (sessionHasEnded(sessionError)) return null
    throw sessionError
  }
}

// Asks for the method, not the class: a password manager's extension may answer with an object of its own.
function readCredentialJson(credential: Credential | null, missingMessage: string): unknown {
  if (!credential || !("toJSON" in credential) || typeof credential.toJSON !== "function") throw new Error(missingMessage)
  return credential.toJSON()
}

async function createPasskeyCredential(options: PublicKeyCredentialCreationOptionsJSON): Promise<unknown> {
  const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(options)
  return readCredentialJson(await navigator.credentials.create({ publicKey }), "The browser made no passkey.")
}

// One passkey check: the options the API made for this step, then the credential the passkey signed for them.
async function requestPasskeyApproval(optionsPath: string, optionsBody?: unknown): Promise<unknown> {
  const options = await fetchApiJson<PublicKeyCredentialRequestOptionsJSON>(optionsPath, { method: "POST", body: optionsBody })
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(options)
  return readCredentialJson(await navigator.credentials.get({ publicKey }), "The browser gave no passkey.")
}

export async function signInWithPasskey(): Promise<AccountSession> {
  const credential = await requestPasskeyApproval("/api/v1/sessions/authentication-options")
  return fetchApiJson<AccountSession>("/api/v1/sessions", { method: "POST", body: { credential } })
}

// The payout address changes only behind a fresh passkey check of this account: the options name
// the new address, so the passkey approves exactly that one; the API answers the session with it.
export async function changePayoutAddressWithPasskey(payoutAddress: string): Promise<AccountSession> {
  const credential = await requestPasskeyApproval("/api/v1/account/payout-address/change-options", { payout_address: payoutAddress })
  return fetchApiJson<AccountSession>("/api/v1/account/payout-address", {
    method: "PUT",
    body: { payout_address: payoutAddress, credential },
  })
}

// A new API token behind a fresh passkey check of this account; the answer carries the token once.
export async function createApiTokenWithPasskey(tokenName: string): Promise<CreatedAccountAPIToken> {
  const credential = await requestPasskeyApproval("/api/v1/account/api-tokens/creation-options")
  return fetchApiJson<CreatedAccountAPIToken>("/api/v1/account/api-tokens", {
    method: "POST",
    body: { name: tokenName, credential },
  })
}

// Setting the webhook URL and rotating its secret both ask for a fresh passkey check: either decides where the
// account's invoice events go or what signs them.
export async function setAccountWebhookWithPasskey(webhookUrl: string): Promise<ChangedAccountWebhook> {
  const credential = await requestPasskeyApproval("/api/v1/account/webhook/change-options")
  return fetchApiJson<ChangedAccountWebhook>("/api/v1/account/webhook", { method: "PUT", body: { url: webhookUrl, credential } })
}

export async function rotateAccountWebhookSecretWithPasskey(): Promise<ChangedAccountWebhook & { secret: string }> {
  const credential = await requestPasskeyApproval("/api/v1/account/webhook/change-options")
  return fetchApiJson<ChangedAccountWebhook & { secret: string }>("/api/v1/account/webhook/secret-rotation", { method: "POST", body: { credential } })
}

// Behind a fresh passkey check: it decides where payment news goes.
export async function setAccountDiscordWebhookWithPasskey(discordWebhookUrl: string): Promise<AccountDiscordWebhook> {
  const credential = await requestPasskeyApproval("/api/v1/account/discord-webhook/change-options")
  return fetchApiJson<AccountDiscordWebhook>("/api/v1/account/discord-webhook", {
    method: "PUT",
    body: { url: discordWebhookUrl, credential },
  })
}

// Behind a fresh passkey check: it decides where XMR links pay. The options name the wallet, so the passkey approves
// exactly that one. The view key goes in the PUT body and nowhere else.
export async function setAccountMoneroWalletWithPasskey({
  chainId,
  primaryAddress,
  privateViewKey,
}: {
  chainId: string
  primaryAddress: string
  privateViewKey: string
}): Promise<AccountMoneroWalletSettings> {
  const credential = await requestPasskeyApproval("/api/v1/account/monero-wallet/change-options", { chain_id: chainId, primary_address: primaryAddress })
  return fetchApiJson<AccountMoneroWalletSettings>("/api/v1/account/monero-wallet", {
    method: "PUT",
    body: { chain_id: chainId, primary_address: primaryAddress, private_view_key: privateViewKey, credential },
  })
}

// Makes the account and its first passkey together; answers the new session (signed in).
export async function signUpWithPasskey({
  username,
  payoutAddress,
  passkeyLabel,
}: {
  username: string
  payoutAddress: string
  passkeyLabel: string
}): Promise<AccountSession> {
  const options = await fetchApiJson<PublicKeyCredentialCreationOptionsJSON>("/api/v1/accounts/registration-options", {
    method: "POST",
    body: { username, payout_address: payoutAddress },
  })
  const credential = await createPasskeyCredential(options)
  return fetchApiJson<AccountSession>("/api/v1/accounts", { method: "POST", body: { label: passkeyLabel, credential } })
}

// One more passkey behind a fresh passkey check of this account: a passkey it already has approves, then the new one is
// made. A stolen session alone can't add one.
export async function addAccountPasskey(passkeyLabel: string): Promise<AccountPasskey> {
  const approvalCredential = await requestPasskeyApproval("/api/v1/account/passkeys/addition-options", {})
  const options = await fetchApiJson<PublicKeyCredentialCreationOptionsJSON>("/api/v1/account/passkeys/registration-options", {
    method: "POST",
    body: { credential: approvalCredential },
  })
  const credential = await createPasskeyCredential(options)
  return fetchApiJson<AccountPasskey>("/api/v1/account/passkeys", { method: "POST", body: { label: passkeyLabel, credential } })
}

// An operator-minted enrollment link (`/enroll-passkey#<token>`): the options name the link's account and its passkeys
// as an "add a passkey" ceremony does; they are fetched when the page opens, so a used or expired link says so before
// any prompt.
export async function readPasskeyEnrollmentOptions(enrollmentToken: string): Promise<PublicKeyCredentialCreationOptionsJSON> {
  return fetchApiJson<PublicKeyCredentialCreationOptionsJSON>("/api/v1/passkey-enrollment-links/registration-options", {
    method: "POST",
    body: { token: enrollmentToken },
  })
}

// Makes the passkey from those options and enrolls it; answers the new session (signed in).
export async function enrollPasskeyWithLink(
  enrollmentToken: string,
  { options, passkeyLabel }: { options: PublicKeyCredentialCreationOptionsJSON; passkeyLabel: string },
): Promise<AccountSession> {
  const credential = await createPasskeyCredential(options)
  return fetchApiJson<AccountSession>("/api/v1/passkey-enrollment-links/passkeys", {
    method: "POST",
    body: { token: enrollmentToken, label: passkeyLabel, credential },
  })
}

export async function renameAccountPasskey(accountPasskeyId: string, passkeyLabel: string): Promise<AccountPasskey> {
  return fetchApiJson<AccountPasskey>(`/api/v1/account/passkeys/${accountPasskeyId}`, {
    method: "PATCH",
    body: { label: passkeyLabel },
  })
}

// Behind a fresh passkey check bound to this passkey, so a stolen session can't delete the owner's. Its sessions end
// with it; the last one can't be deleted (400 `last_passkey`).
export async function deleteAccountPasskey(accountPasskeyId: string): Promise<void> {
  const credential = await requestPasskeyApproval(`/api/v1/account/passkeys/${accountPasskeyId}/deletion-options`, {})
  await fetchApiJson<unknown>(`/api/v1/account/passkeys/${accountPasskeyId}/deletion`, { method: "POST", body: { credential } })
}

export async function signOutAccountSession(): Promise<void> {
  await fetchApiJson<unknown>("/api/v1/sessions/current", { method: "DELETE" })
}

export function describePasskeyError(failure: unknown): string {
  if (findApiError(failure)) return describeError(failure)
  if (!(failure instanceof Error)) return "The passkey step failed."
  if (failure.name === "NotAllowedError") return "The passkey prompt was closed or timed out."
  if (failure.name === "InvalidStateError") return "This device already holds a passkey for this account."
  return failure.message || "The passkey step failed."
}

// The first match counts: Edge and Opera also name Chrome, Chrome also names Safari, and Android also names Linux.
const browserPatterns: [name: string, pattern: RegExp][] = [
  ["Edge", /Edg\//],
  ["Opera", /OPR\//],
  ["Firefox", /Firefox\/|FxiOS\//],
  ["Chrome", /Chrome\/|CriOS\//],
  ["Safari", /Safari\//],
]
const systemPatterns: [name: string, pattern: RegExp][] = [
  ["iPhone", /iPhone/],
  ["iPad", /iPad/],
  ["Android", /Android/],
  ["Mac", /Mac OS X|Macintosh/],
  ["Windows", /Windows/],
  ["ChromeOS", /CrOS/],
  ["Linux", /Linux/],
]

// "Chrome on Android", "Safari on iPhone": enough to tell two passkeys apart in /settings. Read from the user agent
// string, which every browser still sends; "Passkey" when it names neither.
export function defaultPasskeyLabel(): string {
  const names = [browserPatterns, systemPatterns]
    .map((patterns) => patterns.find(([, pattern]) => pattern.test(navigator.userAgent))?.[0])
    .filter((name) => name !== undefined)
  return names.join(" on ") || "Passkey"
}
