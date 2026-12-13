import { authJSON, postJSON } from "./api";

export interface DittoAccountLink {
  ditto_user_id: string;
  ditto_email?: string | null;
  granted_scopes?: string[];
  credits_spend_enabled?: boolean;
}

export interface ColdkeyLink extends DittoAccountLink {
  miner_coldkey: string;
}

export interface DittoLinkAvailability {
  enabled: boolean;
  allow_spend_scope?: boolean;
}

export interface ColdkeyLinkStatus extends DittoLinkAvailability {
  link: ColdkeyLink | null;
}

export interface ColdkeyLinkStart {
  attempt_id: string;
  authorize_url: string;
  expires_in: number;
  poll_token: string;
}

export interface ColdkeyLinkAttempt {
  status: "pending" | "identity_verified" | "authenticated" | "linked" | "failed" | "expired";
  error?: string | null;
  ditto_email?: string | null;
  ditto_user_id?: string | null;
  credits_spend_enabled?: boolean;
  coldkey_link?: ColdkeyLink | null;
}

interface InjectedAccount {
  address: string;
  name?: string;
  type?: string;
}

type SignRaw = (request: {
  address: string;
  data: string;
  type: "bytes";
}) => Promise<{ signature: string }>;

interface InjectedWallet {
  enable(name: string): Promise<{
    accounts: { get(): Promise<InjectedAccount[]> };
    signer: { signRaw?: SignRaw };
  }>;
}

export interface ColdkeyAccount extends InjectedAccount {
  source: string;
  signRaw: SignRaw;
}

export async function connectColdkeyWallet(): Promise<ColdkeyAccount[]> {
  const extensions = (window as Window & { injectedWeb3?: Record<string, InjectedWallet> })
    .injectedWeb3;
  if (!extensions || !Object.keys(extensions).length) {
    throw new Error("Open this page in a browser with Polkadot.js, Talisman, or SubWallet.");
  }
  const approvals = await Promise.allSettled(
    Object.entries(extensions).map(async ([source, provider]) => {
      const { accounts, signer } = await provider.enable("DittoBench");
      if (!signer.signRaw) return [];
      return (await accounts.get())
        .filter(
          (account) =>
            // Platform stores the Bittensor (SS58 format 42) address as the key.
            /^5[1-9A-HJ-NP-Za-km-z]{47}$/.test(account.address) &&
            (!account.type || account.type === "sr25519"),
        )
        .map((account) => ({ ...account, source, signRaw: signer.signRaw!.bind(signer) }));
    }),
  );
  const accounts = approvals.flatMap((approval) =>
    approval.status === "fulfilled" ? approval.value : [],
  );
  if (!accounts.length) {
    throw new Error("Allow wallet access and expose an sr25519 Bittensor account, then try again.");
  }
  return accounts;
}

type ColdkeyAction =
  | { kind: "status" | "unlink" }
  | { kind: "start"; enablePayments: boolean; returnTo: string }
  | { kind: "confirm"; attemptId: string };

const COLDKEY_LINK_PATH = "/coldkey/ditto-link";

async function signColdkeyLink(account: ColdkeyAccount, netuid: number, action: ColdkeyAction) {
  const nonce = crypto.randomUUID();
  // Platform signs UTC timestamps with six fractional digits.
  const issuedAt = new Date().toISOString().replace("Z", "000Z");
  const prefix = `ditto-coldkey-ditto-link-${action.kind}:v1:${netuid}`;
  const address = account.address;
  const fields = [prefix];
  if (action.kind === "confirm") fields.push(action.attemptId);
  fields.push(address);
  if (action.kind === "start") fields.push("dashboard", action.enablePayments ? "1" : "0");
  fields.push(nonce, issuedAt);
  const data = Array.from(new TextEncoder().encode(fields.join(":")), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
  const result = await account.signRaw({ address, data: "0x" + data, type: "bytes" });
  // Some wallets return an sr25519 MultiSignature with the 01 type prefix.
  const raw = result.signature.replace(/^0x/i, "");
  const signature = /^01[\da-f]{128}$/i.test(raw) ? raw.slice(2) : raw;
  if (!/^[\da-f]{128}$/i.test(signature)) {
    throw new Error("The wallet did not return a valid sr25519 signature.");
  }
  return { miner_coldkey: address, nonce, issued_at: issuedAt, signature: "0x" + signature };
}

export async function coldkeyLinkNetwork(): Promise<number> {
  const { netuid } = await authJSON<{ netuid: number }>("/public/cla");
  if (!Number.isInteger(netuid) || netuid < 0) throw new Error("Could not identify the subnet.");
  return netuid;
}

export async function checkColdkeyLink(account: ColdkeyAccount, netuid: number) {
  return postJSON<ColdkeyLinkStatus>(
    COLDKEY_LINK_PATH + "/status",
    await signColdkeyLink(account, netuid, { kind: "status" }),
  );
}

export async function startColdkeyLink(
  account: ColdkeyAccount,
  netuid: number,
  enablePayments: boolean,
) {
  const action = {
    kind: "start",
    enablePayments,
    returnTo: location.origin + "/#/reviews?coldkey-ditto=1",
  } as const;
  return postJSON<ColdkeyLinkStart>(COLDKEY_LINK_PATH + "/start", {
    ...(await signColdkeyLink(account, netuid, action)),
    client: "dashboard",
    return_to: action.returnTo,
    enable_payments: enablePayments,
  });
}

function attemptPath(attemptId: string): string {
  return COLDKEY_LINK_PATH + "/attempts/" + encodeURIComponent(attemptId);
}

export function pollColdkeyLink(start: ColdkeyLinkStart) {
  return authJSON<ColdkeyLinkAttempt>(attemptPath(start.attempt_id), {
    headers: { Authorization: "Bearer " + start.poll_token },
  });
}

export async function confirmColdkeyLink(
  account: ColdkeyAccount,
  netuid: number,
  attemptId: string,
) {
  return postJSON<ColdkeyLinkAttempt>(
    attemptPath(attemptId) + "/confirm",
    await signColdkeyLink(account, netuid, { kind: "confirm", attemptId }),
  );
}

export async function unlinkColdkeyLink(account: ColdkeyAccount, netuid: number) {
  await postJSON(
    COLDKEY_LINK_PATH + "/unlink",
    await signColdkeyLink(account, netuid, { kind: "unlink" }),
  );
}
