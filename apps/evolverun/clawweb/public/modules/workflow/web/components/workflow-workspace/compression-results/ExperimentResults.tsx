import { useId, useRef, useState } from "react";
import {
  useCompressionBenchCases,
  useCompressionBenchMetrics,
} from "../../../api/hooks";
import { exportPage, type ExportRows } from "./exportPage";
import { CompressionExperimentBenefit } from "../../CompressionEvidenceViews";
import { AlgorithmComparison } from "./ExperimentResultsAnalysis";
import { emptyFilter, MetricRecords, CaseDetails, Page } from "./ExperimentResultsRecords";
import { tabs, type Props } from "./ExperimentResultsSupport";

function Results({
  data,
  selectedCaseId,
  onSelectCase,
  caseOffset,
  metricOffset,
  onCasePageChange,
  onMetricPageChange,
}: Props) {
  const { run, casePageSize, metricPageSize } = data;
  const caseQuery = useCompressionBenchCases(
    run.runId,
    caseOffset,
    casePageSize,
  );
  const metricQuery = useCompressionBenchMetrics(
    run.runId,
    metricOffset,
    metricPageSize,
  );
  const casePage = caseOffset === 0 ? data.casePage : caseQuery.data;
  const metricPage = metricOffset === 0 ? data.metricPage : metricQuery.data;
  const id = useId();
  const tabRefs = useRef<HTMLButtonElement[]>([]);
  const [tab, setTab] = useState(selectedCaseId ? 1 : 0);
  const [chosen, setChosen] = useState("");
  const [caseFilter, setCaseFilter] = useState(emptyFilter);
  const [metricFilter, setMetricFilter] = useState(emptyFilter);
  const counts = [
    null,
    casePage?.available ? casePage.rows.length : null,
    metricPage?.available ? metricPage.rows.length : null,
  ];
  const onExport: ExportRows = (headers, rows) =>
    exportPage(run.runId, tabs[tab], headers, rows);
  function activate(index: number) {
    setTab(index);
    tabRefs.current[index]?.focus();
  }
  function drillDown(key: string) {
    setChosen(key);
    setCaseFilter({ ...emptyFilter, algorithm: key });
    activate(1);
  }
  return (
    <div className="@container min-w-0 space-y-4 text-sm text-foreground">
      <div
        role="tablist"
        aria-label="运行详情视图"
        className="flex gap-4 border-b border-border @md:gap-7"
      >
        {tabs.map((name, i) => (
          <button
            key={name}
            ref={(el) => {
              tabRefs.current[i] = el;
            }}
            type="button"
            id={`${id}-tab-${i}`}
            role="tab"
            aria-selected={tab === i}
            aria-controls={`${id}-panel-${i}`}
            tabIndex={tab === i ? 0 : -1}
            onClick={() => setTab(i)}
            onKeyDown={(e) => {
              const next = {
                Home: 0,
                End: 2,
                ArrowRight: (i + 1) % 3,
                ArrowLeft: (i + 2) % 3,
              }[e.key];
              if (next != null) {
                e.preventDefault();
                activate(next);
              }
            }}
            className="flex items-center gap-2 whitespace-nowrap border-b-2 border-transparent py-3 font-medium text-muted-foreground hover:text-foreground aria-selected:border-primary aria-selected:text-primary"
          >
            {name}
            {counts[i] != null && (
              <span
                aria-hidden="true"
                className="hidden rounded-full bg-muted px-2 py-0.5 text-xs @md:inline"
              >
                {counts[i]}
              </span>
            )}
          </button>
        ))}
      </div>
      {tabs.map((name, i) => (
        <div
          key={name}
          role="tabpanel"
          id={`${id}-panel-${i}`}
          aria-labelledby={`${id}-tab-${i}`}
          hidden={i !== tab}
        >
          {i === tab &&
            (tab === 2 ? (
              <Page
                label="指标"
                page={metricPage}
                offset={metricOffset}
                limit={metricPageSize}
                error={metricQuery.error}
                onChange={(offset) => {
                  setMetricFilter(emptyFilter);
                  onMetricPageChange(offset);
                }}
              >
                {(metrics, partial) => (
                  <MetricRecords
                    metrics={metrics}
                    partial={partial}
                    filter={metricFilter}
                    onFilter={setMetricFilter}
                    onExport={onExport}
                  />
                )}
              </Page>
            ) : (
              <Page
                label="Case"
                page={casePage}
                offset={caseOffset}
                limit={casePageSize}
                error={caseQuery.error}
                onChange={(offset) => {
                  setCaseFilter(emptyFilter);
                  onCasePageChange(offset);
                }}
              >
                {(cases, partial) =>
                  tab === 0 ? (
                    <>
                      <CompressionExperimentBenefit
                        cases={cases}
                        partial={partial}
                      />
                      <AlgorithmComparison
                        cases={cases}
                        partial={partial}
                        chosen={chosen}
                        onSelect={setChosen}
                        onCases={drillDown}
                        onExport={onExport}
                      />
                    </>
                  ) : (
                    <CaseDetails
                      cases={cases}
                      partial={partial}
                      filter={caseFilter}
                      onFilter={setCaseFilter}
                      selectedCaseId={selectedCaseId}
                      onSelectCase={onSelectCase}
                      onExport={onExport}
                    />
                  )
                }
              </Page>
            ))}
        </div>
      ))}
    </div>
  );
}

export default function ExperimentResults(props: Props) {
  return <Results key={props.data.run.runId} {...props} />;
}
