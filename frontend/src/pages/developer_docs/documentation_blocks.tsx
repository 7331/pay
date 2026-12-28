// The building blocks of the developer docs: code with a copy button, a request with its answer, a fold and a list.
import { ChevronRight } from "lucide-react"
import { type ReactNode, useContext } from "react"

import { TapToCopyButton } from "@/components/tap_to_copy_button"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { CodeLanguageContext } from "@/pages/developer_docs/code_language_context"
import type { DocumentationExampleResponse } from "@/pages/developer_docs/developer_docs_responses"
import { type APIRequestExample, codeLanguages } from "@/pages/developer_docs/request_example_builder"

// Scrolls sideways instead of wrapping, since a wrapped Python line loses its indentation. The focus ring is drawn
// inside, where the card's rounded corners do not cut it off.
export function DocumentationCode({ label, code }: { label: string; code: string }) {
  return (
    <pre tabIndex={0} role="region" aria-label={label} className="overflow-x-auto p-4 text-[13px] leading-relaxed whitespace-pre focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-foreground"><code>{code}</code></pre>
  )
}

export function DocumentationCard({ title, textToCopy, copyLabel, children }: { title: string; textToCopy: string; copyLabel: string; children: ReactNode }) {
  return (
    <div className="min-w-0 overflow-hidden rounded-xl border bg-muted/40">
      <div className="flex min-h-11 items-center justify-between gap-3 border-b px-4">
        <span className="text-xs font-medium text-muted-foreground">{title}</span>
        <TapToCopyButton textToCopy={textToCopy} accessibleLabel={copyLabel} feedbackShownBy="trailing_icon" className="flex min-h-11 items-center gap-2 px-2 text-xs text-foreground">
          Copy
        </TapToCopyButton>
      </div>
      {children}
    </div>
  )
}

export function DocumentationCodeBlock({ title, code }: { title: string; code: string }) {
  return (
    <DocumentationCard title={title} textToCopy={code} copyLabel={`Copy ${title}`}>
      <DocumentationCode label={title} code={code} />
    </DocumentationCard>
  )
}

// A request in every language, with the API's real answer folded under it.
export function DocumentationRequest({ example, response }: { example: APIRequestExample; response?: DocumentationExampleResponse }) {
  const { codeLanguage, chooseCodeLanguage } = useContext(CodeLanguageContext)
  const { route, codeByLanguage } = example
  const codeSamples = codeLanguages.flatMap((language) => {
    const code = codeByLanguage[language]
    return code === undefined ? [] : [{ language, code }]
  })
  // The SDK has no call for a payer's own requests: `requests` shows then.
  const shownSample = codeSamples.find(({ language }) => language === codeLanguage) ?? { language: "requests", code: codeByLanguage.requests }
  return (
    <DocumentationCard title={route} textToCopy={shownSample.code} copyLabel={`Copy ${route} (${shownSample.language})`}>
      <Tabs
        value={shownSample.language}
        onValueChange={(value) => {
          const pickedLanguage = codeLanguages.find((language) => language === value)
          if (pickedLanguage) chooseCodeLanguage(pickedLanguage)
        }}
        className="gap-0"
      >
        <TabsList variant="line" aria-label={`${route}: language`} className="w-full justify-start gap-0 border-b px-2 group-data-horizontal/tabs:h-11">
          {codeSamples.map(({ language }) => (
            <TabsTrigger key={language} value={language} className="h-11 flex-none px-3 text-xs group-data-horizontal/tabs:after:bottom-0">
              {language}
            </TabsTrigger>
          ))}
        </TabsList>
        {codeSamples.map(({ language, code }) => (
          // The code inside takes the keyboard focus, so the panel does not.
          <TabsContent key={language} value={language} tabIndex={-1}>
            <DocumentationCode label={`${route} in ${language}`} code={code} />
          </TabsContent>
        ))}
      </Tabs>
      {response && (
        <details className="documentation-response group border-t">
          <summary className="flex min-h-11 list-none items-center gap-2 px-4 text-xs font-medium text-muted-foreground [&::-webkit-details-marker]:hidden">
            <ChevronRight aria-hidden="true" className="size-4 shrink-0 transition-transform group-open:rotate-90" />
            Response
            <span className="min-w-0 truncate font-mono font-normal">{response.statusText}</span>
          </summary>
          <div className="max-h-[28rem] overflow-y-auto border-t">
            <DocumentationCode label={`${route}: example response`} code={response.body} />
          </div>
        </details>
      )}
    </DocumentationCard>
  )
}

// One line until it is opened, so the page stays short.
export function DocumentationFold({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details>
      <summary>{title}</summary>
      <div className="space-y-4 pt-2 pb-5">{children}</div>
    </details>
  )
}

export function DocumentationReference({ children }: { children: ReactNode }) {
  return <dl className="documentation-reference">{children}</dl>
}

// One field, status or error and what it means.
export function ReferenceEntry({ name, children }: { name: string; children: ReactNode }) {
  return (
    <div>
      <dt><code>{name}</code></dt>
      <dd>{children}</dd>
    </div>
  )
}
