import { Link, useNavigate, useParams } from "react-router";

import { api } from "../api";
import { LateTag } from "../components/TestResults";
import { EvidenceNote, LevelBadge, PageError, useLoad } from "../components/ui";
import { formatDateTime, formatDuration } from "../shared/summary";
import { dashboardTestsText } from "./testResults";

export function DashboardPage() {
  const labId = Number(useParams().labId);
  const navigate = useNavigate();
  const dashboard = useLoad(() => api.dashboard(labId), [labId]);

  if (dashboard.error) {
    return (
      <PageError
        error={dashboard.error}
        status={dashboard.errorStatus}
        backTo={`/labs/${labId}`}
        backLabel="Back to the lab"
        retry={dashboard.reload}
      />
    );
  }
  if (!dashboard.data) return <p className="page">Loading...</p>;
  const data = dashboard.data;

  return (
    <div className="page wide">
      <p>
        <Link to={`/labs/${labId}`}>Lab settings</Link>
      </p>
      <h1>Dashboard: {data.lab.title}</h1>
      <p className="muted">{data.lab.due_at ? `Due ${formatDateTime(data.lab.due_at)}` : "No due date set."}</p>
      <EvidenceNote />

      <section className="panel">
        <h2>Students</h2>
        <p className="muted small-text">Click a row to open the student's replay. Numbers are counts from the record, not scores.</p>
        <div className="table-scroll">
          <table className="clickable">
            <thead>
              <tr>
                <th>Student</th>
                <th>Submitted</th>
                <th>Active time</th>
                <th>Runs</th>
                <th>Pastes from outside</th>
                <th>AI questions</th>
                <th>Tests passed</th>
                <th>Replay matches</th>
              </tr>
            </thead>
            <tbody>
              {data.students.map((student) => {
                const open = () => student.workspace_id && navigate(`/workspaces/${student.workspace_id}/replay`);
                return (
                  <tr
                    key={student.user_id}
                    onClick={open}
                    className={student.workspace_id ? "" : "not-started"}
                    tabIndex={student.workspace_id ? 0 : -1}
                    onKeyDown={(event) => event.key === "Enter" && open()}
                  >
                    <td>
                      {student.name}
                      <div className="muted small-text">{student.email}</div>
                    </td>
                    <td>
                      {student.submitted_at ? formatDateTime(student.submitted_at) : student.started ? "not yet" : "not started"}{" "}
                      <LateTag late={student.late} />
                    </td>
                    <td>{formatDuration(student.active_seconds)}</td>
                    <td>{student.runs}</td>
                    <td>
                      {student.pastes}
                      {student.pastes > 0 && <span className="muted small-text"> ({student.paste_chars} chars)</span>}
                    </td>
                    <td>{student.ai_questions}</td>
                    <td>
                      {dashboardTestsText(student)}
                      {student.tests_incomplete && (
                        <div className="muted small-text">some tests did not run: the runner was unavailable</div>
                      )}
                    </td>
                    <td>{student.replay_matches === null ? "" : student.replay_matches ? "yes" : "no"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        {data.students.length === 0 && <p className="muted">No students in this course yet.</p>}
      </section>

      <section className="panel">
        <h2>Class view by section</h2>
        <div className="section-grid">
          {data.class_view.map((section) => (
            <div key={section.section_id} className="panel inner">
              <div className="row">
                <h3>{section.title}</h3>
                <LevelBadge level={section.ai_level} />
              </div>
              <table>
                <tbody>
                  <tr>
                    <td>Students started</td>
                    <td>{section.students_started}</td>
                  </tr>
                  <tr>
                    <td>Median active time</td>
                    <td>{formatDuration(section.median_active_seconds)}</td>
                  </tr>
                  <tr>
                    <td>Median runs</td>
                    <td>{section.median_runs}</td>
                  </tr>
                  <tr>
                    <td>Total runs</td>
                    <td>{section.total_runs}</td>
                  </tr>
                  <tr>
                    <td>Tutor questions</td>
                    <td>{section.tutor_questions}</td>
                  </tr>
                </tbody>
              </table>
              {section.topics.length > 0 && (
                <>
                  <h4>Most asked about</h4>
                  <ul className="plain-list">
                    {section.topics.map((topic) => (
                      <li key={topic.label}>
                        <strong>{topic.label}</strong> <span className="muted">({topic.count})</span>
                        <ul>
                          {topic.examples.map((example, index) => (
                            <li key={index} className="small-text">
                              "{example}"
                            </li>
                          ))}
                        </ul>
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
