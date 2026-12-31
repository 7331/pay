import { ArrowUpRight } from "lucide-react"
import { useEffect, useState } from "react"
import { Link } from "react-router"
import "./developer_docs.css"

import { BrandMark } from "@/components/brand_mark"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/class_names"
import { CodeLanguageContext } from "@/pages/developer_docs/code_language_context"
import { sourceCodeURL } from "@/pages/developer_docs/developer_docs_examples"
import {
  APIBasicsSection,
  CSVExportSection,
  CustomerAddressesSection,
  ExchangeRatesSection,
  InvoicesSection,
  NetworksSection,
  PaymentStatusSection,
  QuantityLinksSection,
  QuickstartSection,
  RunYourOwnSection,
  ScheduledInvoicesSection,
  WebhooksSection,
} from "@/pages/developer_docs/documentation_sections"
import type { CodeLanguage } from "@/pages/developer_docs/request_example_builder"

const documentationSections = [
  { id: "quickstart", title: "Quickstart", Content: QuickstartSection },
  { id: "api", title: "API basics", Content: APIBasicsSection },
  { id: "webhooks", title: "Webhooks", Content: WebhooksSection },
  { id: "invoices", title: "Invoices", Content: InvoicesSection },
  { id: "status", title: "Payment status", Content: PaymentStatusSection },
  { id: "networks", title: "Networks & coins", Content: NetworksSection },
  { id: "quantity-links", title: "Quantity links", Content: QuantityLinksSection },
  { id: "scheduled-invoices", title: "Scheduled invoices", Content: ScheduledInvoicesSection },
  { id: "deposit-addresses", title: "Customer addresses", Content: CustomerAddressesSection },
  { id: "rates", title: "Exchange rates", Content: ExchangeRatesSection },
  { id: "export", title: "CSV export", Content: CSVExportSection },
  { id: "run-your-own", title: "Run your own", Content: RunYourOwnSection },
]

// The section under the header, so the list beside the text shows where the reader is.
function useShownSectionID(): string {
  const [shownSectionID, setShownSectionID] = useState("quickstart")
  useEffect(() => {
    const observer = new IntersectionObserver(
      (entries) => {
        const enteredSection = entries.find((entry) => entry.isIntersecting)
        if (enteredSection) setShownSectionID(enteredSection.target.id)
      },
      // Only a thin line under the sticky header counts, so one section is shown at a time.
      { rootMargin: "-20% 0px -79% 0px" },
    )
    for (const section of document.querySelectorAll(".documentation-prose > section")) observer.observe(section)
    return () => observer.disconnect()
  }, [])
  return shownSectionID
}

function DocumentationNavigation({ shownSectionID }: { shownSectionID?: string }) {
  return (
    <nav aria-label="Developer docs" className="grid grid-cols-2 gap-x-3 lg:grid-cols-1">
      {documentationSections.map(({ id, title }) => (
        <a
          key={id}
          href={`#${id}`}
          aria-current={id === shownSectionID ? "location" : undefined}
          className={cn(
            "flex min-h-11 items-center rounded-lg px-3 text-sm text-muted-foreground hover:bg-muted hover:text-foreground lg:min-h-9",
            id === shownSectionID && "bg-muted font-medium text-foreground",
          )}
        >
          {title}
        </a>
      ))}
    </nav>
  )
}

export function DeveloperDocsPage() {
  const [codeLanguage, setCodeLanguage] = useState<CodeLanguage>("sdk")
  const shownSectionID = useShownSectionID()

  // The page loads after the browser looked for the link's #section, so it has to be scrolled to here.
  useEffect(() => {
    document.getElementById(window.location.hash.slice(1))?.scrollIntoView()
  }, [])

  return (
    <div className="developer-docs min-h-dvh bg-background">
      <title>Developer docs · pay-7331</title>
      <meta name="description" content="Create a crypto invoice from Python or curl, read its status, and get a signed webhook when it is paid." />
      <a href="#quickstart" className="sr-only focus:not-sr-only focus:fixed focus:top-3 focus:left-3 focus:z-30 focus:rounded-lg focus:bg-background focus:p-3 focus:ring-2">Skip to quickstart</a>
      <header className="sticky top-0 z-20 border-b bg-background/95 backdrop-blur">
        <div className="mx-auto flex min-h-16 max-w-6xl items-center justify-between gap-4 px-5 lg:px-8">
          <div className="flex items-center gap-4">
            <BrandMark />
            <span className="border-l pl-4 text-sm text-muted-foreground">Docs</span>
          </div>
          <div className="flex items-center gap-1">
            <Button variant="ghost" className="min-h-11" asChild>
              <a id="docs_source_code_link" href={sourceCodeURL}>GitHub <ArrowUpRight className="hidden size-4 sm:block" /></a>
            </Button>
            <Button variant="ghost" className="-mr-2.5 min-h-11" asChild>
              <Link to="/">Open pay</Link>
            </Button>
          </div>
        </div>
      </header>
      <div className="mx-auto max-w-6xl px-5 lg:grid lg:grid-cols-[200px_minmax(0,1fr)] lg:gap-12 lg:px-8">
        <aside className="hidden lg:block">
          <div className="sticky top-24 py-8">
            <p className="mb-3 px-3 text-sm font-semibold">Developer docs</p>
            <DocumentationNavigation shownSectionID={shownSectionID} />
          </div>
        </aside>
        <main className="min-w-0 max-w-[720px] py-10 lg:pt-12 lg:pb-[40vh]">
          <div className="mb-9 space-y-4">
            <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">Accept crypto payments</h1>
            <p className="text-lg leading-relaxed text-muted-foreground">Make an invoice and send your customer the link. The money goes straight to your own wallet, and we never hold it.</p>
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
