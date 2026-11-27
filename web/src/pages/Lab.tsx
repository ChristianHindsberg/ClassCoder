import { lazy } from "react";
import { useParams } from "react-router";

import { api } from "../api";
import { PageError, useLoad } from "../components/ui";
import { LabProfessor } from "./LabProfessor";

// The student editor loads Monaco and xterm.js, so it is split from the first page load.
const LabStudent = lazy(() => import("./LabStudent"));

export function LabPage() {
  const labId = Number(useParams().labId);
  const lab = useLoad(() => api.lab(labId), [labId]);
  if (lab.error) return <PageError error={lab.error} status={lab.errorStatus} retry={lab.reload} />;
  if (!lab.data) return <p className="page">Loading...</p>;
  if (lab.data.role === "professor") return <LabProfessor lab={lab.data} reload={lab.reload} />;
  return <LabStudent lab={lab.data} />;
}
