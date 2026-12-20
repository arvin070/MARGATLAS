import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { CoWorker } from "../../src/components/CoWorker";
import { Markdown } from "../../src/markdown";
import { jsonResponse, withApp } from "./helpers";

describe("CoWorker answer rendering", () => {
  it("never interprets HTML in answers and turns [C1] into source links", async () => {
    const onCite = vi.fn();
    const { container } = render(<Markdown text={"**P1** item <img src=x onerror=alert(1)> [C1]\n- a\n> quoted"} onCite={onCite} />);
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/<img src=x/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Source C1" }));
    expect(onCite).toHaveBeenCalledWith("C1");
    expect(container.querySelector("blockquote")).toHaveTextContent("quoted");
  });

  it("sends the question with the selected survey and shows interpretation and sources", async () => {
    const f = vi.fn().mockResolvedValue(
      jsonResponse({
        question: "q", refused: false, answer_markdown: "1 assessed item(s) [C1]", tool_call: { tool: "urgent_inspection", params: { levels: ["P1", "P2"] } },
        interpretation: { tool: "urgent_inspection", params: {}, interpreter: "rules", confidence: "high", explanation: "" },
        citations: [{ id: "C1", layer: "assessments", record_id: "hza_X", survey_id: "svy_TEST", label: "pothole at chainage 10" }],
        data_status: ["synthetic"], uncertainty_notes: [],
      }),
    );
    vi.stubGlobal("fetch", f);
    withApp(<CoWorker />, "viewer");
    await userEvent.type(screen.getByLabelText("Question"), "Which road segments require urgent inspection?");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByText(/Understood as: Urgent inspection/)).toBeInTheDocument();
    expect(screen.getByText("Sources (1)")).toBeInTheDocument();
    expect(JSON.parse(f.mock.calls[0][1].body)).toEqual({ question: "Which road segments require urgent inspection?", survey_id: "svy_TEST" });
  });

  it("shows refusals plainly", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(jsonResponse({
      question: "q", refused: true, answer_markdown: "I can't do that: the CoWorker is read-only and cannot approve.", tool_call: null,
      interpretation: null, citations: [], data_status: [], uncertainty_notes: [],
    })));
    withApp(<CoWorker />, "engineer");
    await userEvent.type(screen.getByLabelText("Question"), "approve this recommendation");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByText(/read-only and cannot approve/)).toBeInTheDocument();
  });
});
