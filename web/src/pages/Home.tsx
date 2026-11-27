import { useState, type FormEvent } from "react";
import { Link } from "react-router";

import { api } from "../api";
import { useAuth } from "../auth";
import { ErrorText, errorMessage, useLoad } from "../components/ui";

export function HomePage() {
  const { user } = useAuth();
  const courses = useLoad(() => api.courses(), []);
  const [name, setName] = useState("");
  const [term, setTerm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const canCreate = user?.role === "professor" || user?.role === "admin";

  async function create(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await api.createCourse(name.trim(), term.trim());
      setName("");
      setTerm("");
      courses.reload();
    } catch (problem) {
      setError(errorMessage(problem));
    }
  }

  return (
    <div className="page">
      <h1>My courses</h1>
      <ErrorText error={courses.error} />
      {courses.data && courses.data.length === 0 && (
        <p className="muted">
          {canCreate ? "You have no courses yet." : "You are not in a course yet. Use the invite link from your professor."}
        </p>
      )}
      <ul className="card-list">
        {courses.data?.map((course) => (
          <li key={course.id} className="card">
            <Link to={`/courses/${course.id}`}>
              <strong>{course.name}</strong>
            </Link>
            <span className="muted">
              {" "}
              {course.term} - {course.role}
            </span>
          </li>
        ))}
      </ul>
      {canCreate && (
        <section className="panel">
          <h2>Create a course</h2>
          <form onSubmit={create} className="row wrap">
            <input placeholder="Course name, e.g. Intro to Python" value={name} onChange={(e) => setName(e.target.value)} required />
            <input placeholder="Term, e.g. Winter 2027" value={term} onChange={(e) => setTerm(e.target.value)} required />
            <button type="submit">Create course</button>
          </form>
          <ErrorText error={error} />
        </section>
      )}
    </div>
  );
}
