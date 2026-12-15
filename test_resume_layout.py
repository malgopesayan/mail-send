import io
import unittest
from datetime import date

from pypdf import PdfReader
from resume_layout import experience_months, render_resume_pdf


class ResumeLayoutTests(unittest.TestCase):
    def setUp(self):
        self.candidate = {"name": "Example Candidate", "email": "example@example.com",
                          "phone": "+91 1234567890", "location": "Pune, India"}
        self.resume = {
            "headline": "Python Developer",
            "summary": "Python developer experienced in building REST APIs and data processing pipelines.",
            "skills": ["Python", "FastAPI", "PostgreSQL", "Pandas", "Docker", "Git"],
            "experience": [{"company": "Example Systems", "role": "Python Developer",
                            "dates": "Jan 2025 - Present",
                            "bullets": ["Developed REST APIs with FastAPI and PostgreSQL.",
                                        "Implemented data validation and automated reporting."]}],
            "projects": [{"name": "Reporting Tool", "bullets": ["Built a Python reporting pipeline."]}],
            "education": ["B.Tech in Computer Science, 2024"],
            "certifications": ["Python Bootcamp"],
        }

    def test_experience_ignores_education_and_overlap(self):
        source = ("EXPERIENCE\nEmployer A\nJan 2025 - Present\nEmployer B\n"
                  "Jun 2025 - Dec 2025\nEDUCATION\n2020 - 2024")
        self.assertEqual(experience_months(source, [], date(2026, 12, 15)), 24)

    def test_longer_experience(self):
        source = "WORK EXPERIENCE\nEmployer A\nJan 2021 - Present\nPROJECTS\n"
        self.assertGreater(experience_months(source, [], date(2026, 12, 15)), 24)

    def test_one_page_searchable(self):
        pdf, preview, count, _ = render_resume_pdf(self.resume, self.candidate, 1)
        reader = PdfReader(io.BytesIO(pdf))
        self.assertEqual(count, 1)
        self.assertEqual(len(reader.pages), 1)
        content = reader.pages[0].extract_text()
        for token in ("Example Candidate", "TECHNICAL SKILLS", "Python",
                      "EXPERIENCE", "Example Systems", "EDUCATION", "B.Tech"):
            self.assertIn(token, content)

    def test_senior_page_limit(self):
        self.resume["experience"] *= 5
        for i, role in enumerate(self.resume["experience"]):
            role["bullets"] = ["Developed REST APIs, automated reporting, and maintained data validation for business systems."] * 6
        pdf, _, count, _ = render_resume_pdf(self.resume, self.candidate, 2)
        self.assertLessEqual(count, 2)
        self.assertEqual(len(PdfReader(io.BytesIO(pdf)).pages), count)


if __name__ == "__main__":
    unittest.main()
