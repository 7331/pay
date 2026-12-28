// The browser wallet (EIP-1193 `window.ethereum`, https://eips.ethereum.org/EIPS/eip-1193): paying an invoice's
// remainder and signing a refund request with `personal_sign` (EIP-191). Only the payer's pages use it, so its
// sentences are in the payer's language.
import * as z from "zod/mini"

import { addressPattern, convertDecimalToBaseUnits } from "@/lib/amount_formatting"
import { findApiError } from "@/lib/api_client"
import type { InvoiceChain, PublicInvoice } from "@/lib/api_types"
import { describePayerError } from "@/lib/payer_errors"
import { readPayerStrings } from "@/lib/payer_language"

interface Eip1193Provider {
  request(arguments_: { method: string; params?: unknown[] }): Promise<unknown>
}

const nestedErrorSchema = z.optional(z.unknown())
// Wallets nest the provider error (MetaMask under `data.originalError`, ethers under `info.error`, others as `cause` or
// `error`), and none promises a shape: a field of another type reads as missing.
const walletErrorSchema = z.object({
  code: z.catch(z.optional(z.union([z.number(), z.string()])), undefined),
  message: z.catch(z.optional(z.string()), undefined),
  cause: nestedErrorSchema,
  error: nestedErrorSchema,
  originalError: nestedErrorSchema,
  data: nestedErrorSchema,
  info: nestedErrorSchema,
})

declare global {
  interface Window {
    ethereum?: Eip1193Provider
  }
}

const erc20TransferSelector = "0xa9059cbb" // transfer(address,uint256)

export function hasBrowserWallet(): boolean {
  return Boolean(window.ethereum && typeof window.ethereum.request === "function")
}

function requireBrowserWallet(): Eip1193Provider {
  if (!window.ethereum) throw new Error(readPayerStrings().noBrowserWallet)
  return window.ethereum
}

export async function requestWalletAccount(): Promise<string> {
  const accounts = z.array(z.string()).safeParse(await requireBrowserWallet().request({ method: "eth_requestAccounts" })).data ?? []
  const [firstAccount] = accounts
  if (firstAccount === undefined) throw new Error(readPayerStrings().walletSharedNoAccount)
  return firstAccount
}

async function switchWalletToChain(chain: InvoiceChain): Promise<void> {
  // A Monero chain has no EVM chain id and no injected wallet; the payer page never offers "Pay with wallet" there.
  if (chain.evm_chain_id === null) throw new Error(readPayerStrings().browserWalletCantPayOn(chain.name))
  const chainIdHex = `0x${chain.evm_chain_id.toString(16)}`
  try {
    await requireBrowserWallet().request({ method: "wallet_switchEthereumChain", params: [{ chainId: chainIdHex }] })
  } catch (switchError) {
    if (collectWalletErrorCodesAndMessages(switchError).codes.includes(4902)) {
      throw new Error(readPayerStrings().walletDoesNotKnowChain(chain.name, chain.evm_chain_id))
    }
    throw switchError
  }
}

function padTo32Bytes(hexWithoutPrefix: string): string {
  return hexWithoutPrefix.toLowerCase().padStart(64, "0")
}

function buildErc20TransferData(recipientAddress: string, baseUnits: bigint): string {
  if (!addressPattern.test(recipientAddress)) throw new Error(`Not an address: ${recipientAddress}`)
  return erc20TransferSelector + padTo32Bytes(recipientAddress.slice(2)) + padTo32Bytes(baseUnits.toString(16))
}

// Sends `amount_remaining` of the invoice's asset to its deposit address (native or ERC-20); returns the tx hash. Null
// when the wallet sent it but answered no hash: throwing then would invite a second payment.
export async function sendInvoicePaymentFromWallet(invoice: PublicInvoice): Promise<string | null> {
  const depositAddress = invoice.deposit_address
  if (!invoice.chain || !invoice.asset || !invoice.amount_remaining || !depositAddress || !addressPattern.test(depositAddress)) {
    throw new Error(readPayerStrings().noDepositAddressYet)
  }
  const sendingAccount = await requestWalletAccount()
  await switchWalletToChain(invoice.chain)
  const baseUnits = convertDecimalToBaseUnits(invoice.amount_remaining, invoice.asset.decimals)
  if (baseUnits <= 0n) throw new Error(readPayerStrings().nothingLeftToPay)
  const transaction = invoice.asset.token_address
    ? { from: sendingAccount, to: invoice.asset.token_address, data: buildErc20TransferData(depositAddress, baseUnits) }
    : { from: sendingAccount, to: depositAddress, value: `0x${baseUnits.toString(16)}` }
  const transactionHash = z.string().safeParse(await requireBrowserWallet().request({ method: "eth_sendTransaction", params: [transaction] }))
  if (!transactionHash.success) console.error("The wallet sent the payment without a transaction hash.", transactionHash.error.issues)
  return transactionHash.data ?? null
}

function encodeTextAsHex(text: string): string {
  return `0x${Array.from(new TextEncoder().encode(text), (byte) => byte.toString(16).padStart(2, "0")).join("")}`
}

// personal_sign takes the message as hex-encoded UTF-8; wallets show it as the original text.
export async function signTextWithWallet(messageText: string, account: string): Promise<string> {
  const signature = z.string().safeParse(
    await requireBrowserWallet().request({ method: "personal_sign", params: [encodeTextAsHex(messageText), account] }),
  )
  if (!signature.success) throw new Error(readPayerStrings().walletReportedError, { cause: signature.error })
  return signature.data
}

// Every code and message in a wallet's error and the errors nested in it, outermost first.
function collectWalletErrorCodesAndMessages(walletError: unknown): { codes: (number | string)[]; messages: string[] } {
  const codes: (number | string)[] = []
  const messages: string[] = []
  const seenErrors = new Set<unknown>()
  const errorsToVisit: unknown[] = [walletError]
  while (errorsToVisit.length > 0 && seenErrors.size < 10) {
    const nestedError = errorsToVisit.shift()
    const parsedError = walletErrorSchema.safeParse(nestedError)
    if (!parsedError.success || seenErrors.has(nestedError)) continue
    seenErrors.add(nestedError)
    const { code, message, cause, error, originalError, data, info } = parsedError.data
    if (code !== undefined) codes.push(code)
    if (message !== undefined) messages.push(message)
    errorsToVisit.push(cause, error, originalError, data, info)
  }
  return { codes, messages }
}

// Plain sentences for the codes a payer meets: EIP-1193's 4001/4100/4200/4900/4901
// (https://eips.ethereum.org/EIPS/eip-1193#provider-errors), EIP-1474's -32002 "Resource unavailable" (MetaMask's
// "request already pending"), and 4902, MetaMask's unknown chain on wallet_switchEthereumChain (EIP-3326 names no
// code). Anything else keeps the wallet's own message, cut short; the page wraps it.
export function describeWalletError(walletError: unknown): string {
  // The refund request's API errors reach here too; they get the API's sentences.
  if (findApiError(walletError)) return describePayerError(walletError)
  const payerStrings = readPayerStrings()
  const { codes, messages } = collectWalletErrorCodesAndMessages(walletError)
  const allMessagesText = messages.join(" ").toLowerCase()
  if (codes.includes(4001) || codes.includes("ACTION_REJECTED") || /user (rejected|denied)/.test(allMessagesText)) {
    return payerStrings.walletDeclined
  }
  if (/insufficient funds|exceeds balance|insufficient balance/.test(allMessagesText)) return payerStrings.walletNotEnoughFunds
  if (codes.includes(4902)) return payerStrings.walletUnknownNetwork
  if (codes.includes(-32002)) return payerStrings.walletRequestAlreadyOpen
  if (codes.includes(4100)) return payerStrings.walletNotLetIn
  if (codes.includes(4900) || codes.includes(4901)) return payerStrings.walletNotConnected
  if (codes.includes(4200)) return payerStrings.walletCantSendFromPage
  const firstMessage = messages[0]?.trim()
  if (!firstMessage) return payerStrings.walletReportedError
  return firstMessage.length > 160 ? `${firstMessage.slice(0, 157)}…` : firstMessage
}
