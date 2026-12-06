"""
Blog Pydantic Models for OpenMNC LLP
Optimized for AI recommendation engines (ChatGPT, Gemini, Claude, Perplexity)
and Google SEO / JSON-LD Article / FAQPage schema.
"""

from datetime import datetime, timezone
from typing import Optional, List, Dict
from pydantic import BaseModel, Field


class BlogModules(BaseModel):
    subtitle: str = ''
    author_bio: str = ''
    key_takeaways_enabled: bool = True
    key_takeaways: List[str] = Field(default_factory=list)
    related_service_enabled: bool = True
    stats_enabled: bool = False
    stats: List[Dict[str,str]] = Field(default_factory=list)


class BlogBase(BlogModules):
    title: str = Field(..., min_length=3, max_length=200, example="How Visionary Founders Turn App Ideas into Scalable Realities")
    slug: str = Field(..., min_length=3, max_length=200, example="turn-app-idea-into-reality")
    category: str = Field(..., example="B2B & Tech Solutions")  # "Student Guidance", "B2B & Tech Solutions", "AI Automation", "Industrial Training"
    target_audience: str = Field("Founders & Solopreneurs", example="Founders & Solopreneurs")  # "12th-Pass Students", "Business Owners", etc.
    excerpt: str = Field(..., max_length=400, example="Step-by-step blueprint on requirement analysis, prototyping, ASO, and marketing.")
    content: str = Field(..., example="Full markdown/html content of the article...")
    cover_image: Optional[str] = None
    cover_alt: Optional[str] = None
    author_name: str = Field("Amit Barai", example="Amit Barai")
    author_role: str = Field("Founder & Director, OpenMNC LLP", example="Founder & Director, OpenMNC LLP")
    tags: List[str] = Field(default_factory=list, example=["App Development", "ASO", "Startup Guide"])
    target_service_slug: str = Field("custom-development", example="custom-development")  # Used for auto-routing CTAs!
    cta_headline: Optional[str] = Field("Have an app or software idea?", example="Have an app or software idea?")
    cta_button_text: Optional[str] = Field("Build Your Idea With OpenMNC →", example="Build Your Idea With OpenMNC →")
    meta_title: Optional[str] = Field(None,min_length=3,max_length=200)
    meta_description: Optional[str] = None
    
    # AEO (AI Engine Optimization) Fields
    problem_statement: Optional[str] = None
    technical_solution: Optional[str] = None
    expected_outcome: Optional[str] = None
    faqs: Optional[List[Dict[str, str]]] = Field(default_factory=list)
    
    is_published: bool = Field(True)


class BlogCreate(BlogBase):
    pass


class BlogUpdate(BlogModules):
    title: Optional[str] = Field(None,min_length=3,max_length=200)
    slug: Optional[str] = Field(None,min_length=3,max_length=200,pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    category: Optional[str] = None
    target_audience: Optional[str] = None
    excerpt: Optional[str] = Field(None,max_length=400)
    content: Optional[str] = None
    cover_image: Optional[str] = None
    cover_alt: Optional[str] = None
    author_name: Optional[str] = None
    author_role: Optional[str] = None
    tags: Optional[List[str]] = None
    target_service_slug: Optional[str] = Field(None,min_length=3,max_length=200,pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    cta_headline: Optional[str] = None
    cta_button_text: Optional[str] = None
    meta_title: Optional[str] = Field(None,min_length=3,max_length=200)
    meta_description: Optional[str] = None
    problem_statement: Optional[str] = None
    technical_solution: Optional[str] = None
    expected_outcome: Optional[str] = None
    faqs: Optional[List[Dict[str, str]]] = None
    is_published: Optional[bool] = None


class BlogOut(BlogBase):
    id: str
    views_count: int = 0
    created_at: datetime
    updated_at: datetime
