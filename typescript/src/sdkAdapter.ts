/**
 * SDK adapter: turn X402 wallet configuration into a `PaymentHandler`
 * compatible with `@acedatacloud/sdk`.
 *
 * Usage:
 *
 *   import { AceDataCloud } from '@acedatacloud/sdk';
 *   import { createX402PaymentHandler } from '@acedatacloud/x402-client';
 *
 *   const client = new AceDataCloud({
 *     paymentHandler: createX402PaymentHandler({
 *       network: 'base',
 *       evmProvider: window.ethereum,
 *       evmAddress: '0x...',
 *     }),
 *   });
 *
 *   // Normal SDK calls work — no Bearer token needed.
 *   await client.openai.chat.completions.create({ ... });
 */

import { signEVMPayment, signEVMUptoPayment } from './evm.js';
import { signSolanaPayment } from './solana.js';
import type {
  EVMProvider,
  PaymentRequirement,
  SolanaWalletAdapter,
  X402PaymentEnvelope,
} from './types.js';

/** Options for `createX402PaymentHandler`. */
export interface X402PaymentHandlerOptions {
  /** Preferred payment network. */
  network:
    | 'solana'
    | 'base'
    | 'arbitrum'
    | 'eip155:42161'
    | 'eip155:8453'
    | 'solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp';
  /** Solana wallet adapter (required if network=solana). */
  solanaWallet?: SolanaWalletAdapter;
  /** Trusted recipient for this network. On Solana supply the owner PDA, not its ATA. */
  expectedPayTo?: string;
  /** Optional Solana RPC used only to fetch a recent blockhash. */
  solanaRpcUrl?: string;
  /** EVM EIP-1193 provider (required if network is EVM). */
  evmProvider?: EVMProvider;
  /** EVM account address (required if network is EVM). */
  evmAddress?: string;
  /**
   * When the server offers multiple schemes for the chosen network, prefer
   * this one. Use `"upto"` for metered chat APIs (Permit2-based, settles for
   * the actual usage) and `"exact"` for fixed-price endpoints. Falls back to
   * the first available accept entry when the preferred scheme is absent.
   */
  preferScheme?: 'exact' | 'upto';
}

/** Minimal shape of the SDK's PaymentHandler context. Duplicated here
 *  so this package does not need a dependency on `@acedatacloud/sdk`. */
interface SdkPaymentHandlerContext {
  url: string;
  method: string;
  body?: unknown;
  accepts: PaymentRequirement[];
}

interface SdkPaymentHandlerResult {
  headers: Record<string, string>;
}

function encodePaymentHeader(envelope: X402PaymentEnvelope): string {
  // Browser-first; fall back to Buffer in Node.
  if (typeof btoa === 'function') {
    return btoa(JSON.stringify(envelope));
  }
  return Buffer.from(JSON.stringify(envelope), 'utf8').toString('base64');
}

function selectRequirement(
  accepts: PaymentRequirement[],
  network: string,
  preferScheme?: string
): PaymentRequirement | undefined {
  const matches = accepts.filter((r) => r.network === network);
  if (matches.length === 0) return undefined;
  if (preferScheme) {
    const preferred = matches.find((r) => r.scheme === preferScheme);
    if (preferred) return preferred;
  }
  return matches[0];
}

const NETWORK_ALIASES: Record<string, string> = {
  base: 'eip155:8453',
  arbitrum: 'eip155:42161',
  solana: 'solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp',
};

/**
 * Build a `PaymentHandler` function that `@acedatacloud/sdk` can invoke
 * when the API returns `402 Payment Required`.
 */
export function createX402PaymentHandler(
  options: X402PaymentHandlerOptions
): (ctx: SdkPaymentHandlerContext) => Promise<SdkPaymentHandlerResult> {
  const { network, solanaWallet, solanaRpcUrl, evmProvider, evmAddress, preferScheme } = options;

  const canonicalNetwork = NETWORK_ALIASES[network] ?? network;
  if (!Object.values(NETWORK_ALIASES).includes(canonicalNetwork)) {
    throw new Error(`Unsupported payment network: ${network}`);
  }
  const isSolana = canonicalNetwork.startsWith('solana:');
  const isEvm = canonicalNetwork.startsWith('eip155:');

  if (isSolana && !solanaWallet) {
    throw new Error('solanaWallet is required when network="solana"');
  }
  if (isEvm && (!evmProvider || !evmAddress)) {
    throw new Error('evmProvider and evmAddress are required for EVM networks');
  }

  const { expectedPayTo } = options;
  if (expectedPayTo !== undefined) {
    const pattern = isEvm ? /^0x[0-9a-fA-F]{40}$/ : /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;
    if (typeof expectedPayTo !== 'string' || !pattern.test(expectedPayTo)
        || expectedPayTo === '0x' + '0'.repeat(40) || expectedPayTo === '1'.repeat(32)) {
      throw new Error('Invalid expected x402 receiver');
    }
  }

  return async function x402PaymentHandler(ctx: SdkPaymentHandlerContext) {
    let requirement = selectRequirement(ctx.accepts, canonicalNetwork, preferScheme);
    if (!requirement) {
      const available = ctx.accepts.map((a) => a.network).join(', ') || '<none>';
      throw new Error(
        `X402: no payment requirement for network "${canonicalNetwork}". Available: ${available}`
      );
    }

    if (expectedPayTo !== undefined) {
      const to = requirement.payTo;
      if (typeof to !== 'string' || (isEvm
        ? to.toLowerCase() !== expectedPayTo.toLowerCase()
        : to !== expectedPayTo)) {
        throw new Error('Unexpected x402 payment recipient');
      }
      requirement = { ...requirement, payTo: expectedPayTo };
    }

    let envelope: X402PaymentEnvelope;
    if (isSolana) {
      envelope = await signSolanaPayment(requirement, solanaWallet!, solanaRpcUrl);
    } else if (requirement.scheme === 'upto') {
      envelope = await signEVMUptoPayment(requirement, evmProvider!, evmAddress!);
    } else {
      envelope = await signEVMPayment(requirement, evmProvider!, evmAddress!);
    }
    return { headers: { 'PAYMENT-SIGNATURE': encodePaymentHeader(envelope) } };
  };
}
