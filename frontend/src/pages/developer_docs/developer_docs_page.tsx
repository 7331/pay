import { ArrowUpRight } from "lucide-react"
import { useEffect, useState } from "react"
import { Link } from "react-router"

import { BrandMark } from "@/components/brand_mark"
import { SandboxBanner } from "@/components/sandbox_banner"
import { Button } from "@/components/ui/button"
import { deploymentIsSandbox } from "@/lib/deployment_mode"
import { CodeLanguageContext } from "@/pages/developer_docs/code_language_context"
import { CSVExportSection } from "@/pages/developer_docs/csv_export_section"
import { CustomerAddressesSection } from "@/pages/developer_docs/customer_addresses_section"
import { ExchangeRatesSection } from "@/pages/developer_docs/exchange_rates_section"
import { InvoicesSection } from "@/pages/developer_docs/invoices_section"
import { NetworksSection } from "@/pages/developer_docs/networks_section"
import { PaymentStatusSection } from "@/pages/developer_docs/payment_status_section"
import { QuantityLinksSection } from "@/pages/developer_docs/quantity_links_section"
import { QuickstartSection } from "@/pages/developer_docs/quickstart_section"
import type { CodeLanguage } from "@/pages/developer_docs/request_example_builder"
import { SandboxSection } from "@/pages/developer_docs/sandbox_section"
import { ScheduledInvoicesSection } from "@/pages/developer_docs/scheduled_invoices_section"
import { WebhooksSection } from "@/pages/developer_docs/webhooks_section"
import "./developer_docs.css"

const documentationSections = [
  { id: "quickstart", title: "Quickstart", Content: QuickstartSection },
  { id: "webhooks", title: "Webhooks", Content: WebhooksSection },
  { id: "invoices", title: "Invoices", Content: InvoicesSection },
  { id: "status", title: "Payment status", Content: PaymentStatusSection },
  { id: "networks", title: "Networks & coins", Content: NetworksSection },
  { id: "quantity-links", title: "Quantity links", Content: QuantityLinksSection },
  { id: "scheduled-invoices", title: "Scheduled invoices", Content: ScheduledInvoicesSection },
  { id: "deposit-addresses", title: "Customer addresses", Content: CustomerAddressesSection },
  { id: "rates", title: "Exchange rates", Content: ExchangeRatesSection },
  { id: "export", title: "CSV export", Content: CSVExportSection },
  // Production's docs leave the sandbox out until it can make invoices.
  ...(deploymentIsSandbox ? [{ id: "sandbox", title: "Sandbox", Content: SandboxSection }] : []),
]

function DocumentationNavigation() {
  return (
    <nav aria-label="Developer docs" className="grid grid-cols-2 gap-x-3 lg:grid-cols-1">
      {documentationSections.map(({ id, title }) => (
        <a key={id} href={`#${id}`} className="flex min-h-11 items-center rounded-lg px-3 text-sm text-muted-foreground hover:bg-muted hover:text-foreground">
          {title}
        </a>
      ))}
    </nav>
  )
}

export function DeveloperDocsPage() {
  const [codeLanguage, setCodeLanguage] = useState<CodeLanguage>("sdk")

  // The page loads after the browser looked for the link's #section, so it has to be scrolled to here.
  useEffect(() => {
    document.getElementById(window.location.hash.slice(1))?.scrollIntoView()
  }, [])

  return (
    <div className="developer-docs min-h-dvh bg-background">
      <title>Developer docs · pay-7331</title>
      <meta name="description" content="Create a crypto invoice from Python or curl, read its status, and get a signed webhook when it is paid." />
      <a href="#quickstart" className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-30 focus:rounded-lg focus:bg-background focus:p-3 focus:ring-2">Skip to quickstart</a>
      <SandboxBanner className="mx-5 mt-3 lg:mx-8" />
      <header className="sticky top-0 z-20 border-b bg-background/95 backdrop-blur">
        <div className="mx-auto flex min-h-16 max-w-6xl items-center justify-between gap-4 px-5 lg:px-8">
          <div className="flex items-center gap-4">
            <BrandMark />
            <span className="border-l pl-4 text-sm text-muted-foreground">Docs</span>
          </div>
          <Button variant="ghost" className="min-h-11" asChild>
            <Link to="/">Open pay <ArrowUpRight className="size-4" /></Link>
          </Button>
        </div>
      </header>
      <div className="mx-auto max-w-6xl px-5 lg:grid lg:grid-cols-[200px_minmax(0,1fr)] lg:gap-12 lg:px-8">
        <aside className="hidden lg:block">
          <div className="sticky top-24 py-8">
            <p className="mb-3 px-3 text-sm font-semibold">Developer docs</p>
            <DocumentationNavigation />
          </div>
        </aside>
        <main className="min-w-0 max-w-[720px] py-10 lg:py-12">
          <div className="mb-9 space-y-4">
            <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">Accept crypto payments</h1>
            <p className="text-lg leading-relaxed text-muted-foreground">Copy, paste, get paid.</p>
            <div className="rounded-xl border p-2 lg:hidden"><DocumentationNavigation /></div>
          </div>
          <CodeLanguageContext value={{ codeLanguage, chooseCodeLanguage: setCodeLanguage }}>
            <div className="documentation-prose space-y-12">
              {documentationSections.map(({ id, title, Content }) => (
                <section key={id} id={id} aria-labelledby={`${id}-heading`} className="scroll-mt-24 space-y-5 border-t pt-9">
                  <h2 id={`${id}-heading`} className="text-2xl font-semibold tracking-tight">{title}</h2>
                  <Content />
                </section>
              ))}
            </div>
          </CodeLanguageContext>
        </main>
      </div>
    </div>
  )
}
