#!/usr/bin/env python3
"""
ReciMe PDF Converter
Converts ReciMe PDF exports into cleanly formatted, printable recipe pages.

Requirements:
    pip install PyMuPDF reportlab pytesseract Pillow

    Also requires Tesseract OCR to be installed:
    - Windows: Download from https://github.com/UB-Mannheim/tesseract/wiki
      and add to PATH, or set TESSERACT_CMD environment variable
    - macOS: brew install tesseract
    - Linux: sudo apt install tesseract-ocr
"""

import argparse
import io
import json
import math
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import fitz  # PyMuPDF
import numpy as np
from PIL import Image as PILImage, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.lib.utils import ImageReader
from reportlab.platypus import (
    BaseDocTemplate,
    Frame,
    Flowable,
    HRFlowable,
    Image,
    KeepTogether,
    NextPageTemplate,
    PageBreak,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.graphics.shapes import Drawing, Circle, String, Rect
from reportlab.graphics import renderPDF

# Try to import OCR libraries
HAS_TESSERACT = False
HAS_EASYOCR = False

try:
    import pytesseract

    # On Windows, check common installation paths if not in PATH
    if sys.platform == 'win32':
        tesseract_paths = [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            os.path.expanduser(r"~\AppData\Local\Programs\Tesseract-OCR\tesseract.exe"),
        ]
        for path in tesseract_paths:
            if os.path.exists(path):
                pytesseract.pytesseract.tesseract_cmd = path
                break

    # Test if tesseract is actually available
    pytesseract.get_tesseract_version()
    HAS_TESSERACT = True
except Exception:
    pass

# Don't import easyocr at module level due to potential DLL issues
# We'll try to import it lazily when needed

# Global easyocr reader (initialized lazily)
_easyocr_reader = None
_easyocr_import_attempted = False

# =============================================================================
# Font Registration
# =============================================================================

# Track which fonts are available
FONTS_REGISTERED = False
TITLE_FONT = 'Helvetica-Bold'
TITLE_FONT_REGULAR = 'Helvetica'
BODY_FONT = 'Helvetica'
BODY_FONT_BOLD = 'Helvetica-Bold'
BODY_FONT_ITALIC = 'Helvetica-Oblique'


def register_fonts():
    """Register custom TTF fonts if available on the system."""
    global FONTS_REGISTERED, TITLE_FONT, TITLE_FONT_REGULAR, BODY_FONT, BODY_FONT_BOLD, BODY_FONT_ITALIC

    if FONTS_REGISTERED:
        return

    FONTS_REGISTERED = True

    # Font search paths by platform
    if sys.platform == 'win32':
        font_dirs = [
            Path(os.environ.get('WINDIR', 'C:\\Windows')) / 'Fonts',
            Path(os.path.expanduser('~')) / 'AppData' / 'Local' / 'Microsoft' / 'Windows' / 'Fonts',
        ]
    elif sys.platform == 'darwin':
        font_dirs = [
            Path('/System/Library/Fonts'),
            Path('/Library/Fonts'),
            Path(os.path.expanduser('~/Library/Fonts')),
        ]
    else:
        font_dirs = [
            Path('/usr/share/fonts'),
            Path('/usr/local/share/fonts'),
            Path(os.path.expanduser('~/.fonts')),
        ]

    # Try to register Playfair Display for titles (elegant serif display font)
    # Fall back to Georgia, then Palatino, then Times
    title_fonts = [
        ('PlayfairDisplay-Bold', ['PlayfairDisplay-Bold.ttf', 'Playfair Display Bold.ttf']),
        ('Georgia-Bold', ['georgiab.ttf', 'Georgia Bold.ttf', 'Georgia-Bold.ttf']),
        ('Palatino-Bold', ['palatinolinotype-bold.ttf', 'pala-bold.ttf', 'palab.ttf']),
    ]

    title_fonts_regular = [
        ('PlayfairDisplay', ['PlayfairDisplay-Regular.ttf', 'Playfair Display.ttf']),
        ('Georgia', ['georgia.ttf', 'Georgia.ttf']),
        ('Palatino', ['palatinolinotype.ttf', 'pala.ttf']),
    ]

    # Try to register Crimson Text or Source Serif for body (readable serif)
    body_fonts = [
        ('CrimsonText', ['CrimsonText-Regular.ttf', 'Crimson Text Regular.ttf']),
        ('SourceSerif', ['SourceSerif4-Regular.ttf', 'SourceSerifPro-Regular.ttf']),
        ('Georgia', ['georgia.ttf', 'Georgia.ttf']),
        ('Palatino', ['palatinolinotype.ttf', 'pala.ttf']),
    ]

    body_fonts_bold = [
        ('CrimsonText-Bold', ['CrimsonText-Bold.ttf', 'Crimson Text Bold.ttf']),
        ('SourceSerif-Bold', ['SourceSerif4-Bold.ttf', 'SourceSerifPro-Bold.ttf']),
        ('Georgia-Bold', ['georgiab.ttf', 'Georgia Bold.ttf']),
        ('Palatino-Bold', ['palatinolinotype-bold.ttf', 'palab.ttf']),
    ]

    body_fonts_italic = [
        ('CrimsonText-Italic', ['CrimsonText-Italic.ttf', 'Crimson Text Italic.ttf']),
        ('SourceSerif-Italic', ['SourceSerif4-Italic.ttf', 'SourceSerifPro-Italic.ttf']),
        ('Georgia-Italic', ['georgiai.ttf', 'Georgia Italic.ttf']),
        ('Palatino-Italic', ['palatinolinotype-italic.ttf', 'palai.ttf']),
    ]

    def try_register_font(font_name, filenames):
        for font_dir in font_dirs:
            if not font_dir.exists():
                continue
            for filename in filenames:
                # Check direct path
                font_path = font_dir / filename
                if font_path.exists():
                    try:
                        pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
                        return True
                    except Exception:
                        pass
                # Check subdirectories
                for subdir in font_dir.iterdir():
                    if subdir.is_dir():
                        font_path = subdir / filename
                        if font_path.exists():
                            try:
                                pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
                                return True
                            except Exception:
                                pass
        return False

    # Register title font
    for font_name, filenames in title_fonts:
        if try_register_font(font_name, filenames):
            TITLE_FONT = font_name
            break

    for font_name, filenames in title_fonts_regular:
        if try_register_font(font_name, filenames):
            TITLE_FONT_REGULAR = font_name
            break

    # Register body fonts
    for font_name, filenames in body_fonts:
        if try_register_font(font_name, filenames):
            BODY_FONT = font_name
            break

    for font_name, filenames in body_fonts_bold:
        if try_register_font(font_name, filenames):
            BODY_FONT_BOLD = font_name
            break

    for font_name, filenames in body_fonts_italic:
        if try_register_font(font_name, filenames):
            BODY_FONT_ITALIC = font_name
            break


# =============================================================================
# Recipe Categories
# =============================================================================

CATEGORIES = [
    "Breakfast",
    "Main Dishes",
    "Sides",
    "Breads",
    "Desserts",
    "Snacks & Appetizers",
    "Drinks",
    "Uncategorized",
]

# Color scheme
ACCENT_COLOR = colors.HexColor('#c45c26')  # Warm terracotta
ACCENT_COLOR_LIGHT = colors.HexColor('#f5e6de')  # Light warm background
ACCENT_COLOR_DARK = colors.HexColor('#8b3d1a')  # Darker accent
TEXT_COLOR = colors.HexColor('#2d2d2d')  # Near-black for body
TEXT_COLOR_MUTED = colors.HexColor('#666666')  # Muted gray
DIVIDER_COLOR = colors.HexColor('#e0e0e0')  # Light gray


def load_category_images(recipe_book_path: Path) -> dict[str, list[Path]]:
    """Load images from Recipe Book category subfolders.
    
    Maps category names to lists of image file paths.
    Handles folder name variations (e.g., "Main Dishes" -> "Mains").
    """
    category_images = {}
    
    if not recipe_book_path.exists():
        return category_images
    
    # Map CATEGORIES to folder names (handle variations)
    folder_mappings = {
        "Breakfast": ["Breakfast"],
        "Main Dishes": ["Mains", "Main Dishes"],
        "Sides": ["Sides"],
        "Breads": ["Breads"],
        "Desserts": ["Desserts"],
        "Snacks & Appetizers": ["Snacks & Appetizers", "Snacks"],
        "Drinks": ["Drinks"],
        "Uncategorized": ["Uncategorized"],
    }
    
    image_extensions = {'.jpg', '.jpeg', '.png', '.gif', '.webp'}
    
    for category, folder_names in folder_mappings.items():
        images = []
        for folder_name in folder_names:
            folder_path = recipe_book_path / folder_name
            if folder_path.exists() and folder_path.is_dir():
                for file_path in folder_path.iterdir():
                    if file_path.suffix.lower() in image_extensions:
                        images.append(file_path)
                break  # Use first matching folder
        
        if images:
            category_images[category] = images
    
    return category_images


def load_cover_images(recipe_book_path: Path) -> list[Path]:
    """Load images from Recipe Book/Cover Page folder.

    Returns a list of image file paths for the cover page.
    """
    cover_images = []

    if not recipe_book_path.exists():
        return cover_images

    cover_folder = recipe_book_path / "Cover Page"
    if not cover_folder.exists() or not cover_folder.is_dir():
        return cover_images

    image_extensions = {'.jpg', '.jpeg', '.png', '.gif', '.webp'}

    for file_path in cover_folder.iterdir():
        if file_path.suffix.lower() in image_extensions:
            cover_images.append(file_path)

    return cover_images


def get_easyocr_reader():
    """Get or create the easyocr reader (lazy initialization)."""
    global _easyocr_reader, _easyocr_import_attempted, HAS_EASYOCR

    if _easyocr_import_attempted:
        return _easyocr_reader

    _easyocr_import_attempted = True

    try:
        import easyocr
        HAS_EASYOCR = True
        print("  Initializing EasyOCR (first run may download models)...")
        _easyocr_reader = easyocr.Reader(['en'], gpu=False)
        return _easyocr_reader
    except Exception as e:
        print(f"  EasyOCR not available: {e}")
        HAS_EASYOCR = False
        return None


# =============================================================================
# Data Models
# =============================================================================

@dataclass
class IngredientSection:
    """A section of ingredients, optionally with a header."""
    header: str | None = None
    items: list[str] = field(default_factory=list)


@dataclass
class InstructionSection:
    """A section of instructions, optionally with a header."""
    header: str | None = None
    steps: list[str] = field(default_factory=list)


@dataclass
class NutritionInfo:
    """Nutritional information per 100g of finished dish."""
    calories: int = 0
    protein: float = 0.0
    carbs: float = 0.0
    fat: float = 0.0
    fiber: float = 0.0


@dataclass
class Recipe:
    """Parsed recipe data from a ReciMe PDF."""
    title: str
    servings: str = ""
    photo: bytes | None = None
    photo_ext: str = "png"
    ingredients: list[IngredientSection] = field(default_factory=list)
    instructions: list[InstructionSection] = field(default_factory=list)
    nutrition: NutritionInfo | None = None


# =============================================================================
# Nutrition Estimation via OpenAI
# =============================================================================

# Try to import OpenAI
HAS_OPENAI = False
_openai_client = None

try:
    from openai import OpenAI
    HAS_OPENAI = True
except ImportError:
    pass


def get_openai_client():
    """Get or create the OpenAI client."""
    global _openai_client
    if _openai_client is None and HAS_OPENAI:
        api_key = os.environ.get("OPENAI_API_KEY")
        if api_key:
            _openai_client = OpenAI(api_key=api_key)
    return _openai_client


def load_nutrition_cache(input_folder: Path) -> dict:
    """Load cached nutrition data from nutrition_cache.json."""
    cache_file = input_folder / "nutrition_cache.json"
    if cache_file.exists():
        try:
            with open(cache_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_nutrition_cache(input_folder: Path, cache: dict):
    """Save nutrition cache to nutrition_cache.json."""
    cache_file = input_folder / "nutrition_cache.json"
    try:
        with open(cache_file, 'w', encoding='utf-8') as f:
            json.dump(cache, f, indent=2)
    except Exception as e:
        print(f"Warning: Could not save nutrition cache: {e}")


def load_recipe_cache(input_folder: Path) -> dict:
    """Load cached recipe metadata (titles, categories) from recipe_cache.json."""
    cache_file = input_folder / "recipe_cache.json"
    if cache_file.exists():
        try:
            with open(cache_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_recipe_cache(input_folder: Path, cache: dict):
    """Save recipe cache to recipe_cache.json."""
    cache_file = input_folder / "recipe_cache.json"
    try:
        with open(cache_file, 'w', encoding='utf-8') as f:
            json.dump(cache, f, indent=2)
    except Exception as e:
        print(f"Warning: Could not save recipe cache: {e}")


def cleanup_recipe_with_ai(
    raw_title: str,
    filename: str,
    ingredients_sections: list[dict],  # [{"header": "...", "items": [...]}]
    instructions: list[str],
) -> tuple[str, list[dict], list[str]]:
    """Use OpenAI to clean up the recipe title, fix ingredients and instructions.

    Returns: (cleaned_title, cleaned_ingredients_sections, cleaned_instructions)
    """
    client = get_openai_client()
    if not client:
        return raw_title, ingredients_sections, instructions

    # Format ingredients with sections for context
    ingredients_text = ""
    for section in ingredients_sections:
        if section.get("header"):
            ingredients_text += f"\n[SECTION: {section['header']}]\n"
        for item in section.get("items", []):
            ingredients_text += f"- {item}\n"

    # Format instructions for cleanup - number them so AI can reference
    instructions_text = "\n".join(f"{i+1}. {step}" for i, step in enumerate(instructions[:15]))

    prompt = f"""Clean up this recipe data. Fix OCR errors, organize sections, remove garbage.

FILENAME: {filename}
RAW TITLE: {raw_title}

RAW INGREDIENTS (may have misidentified headers/items, OCR errors, garbage):
{ingredients_text}

RAW INSTRUCTIONS (may have OCR errors, broken steps, garbage):
{instructions_text}

Return JSON only:
{{
  "title": "clean title",
  "ingredients": [
    {{"header": "Section Name or null", "items": ["ingredient 1", "ingredient 2"]}},
    {{"header": null, "items": ["ingredient 3"]}}
  ],
  "instructions": ["step 1", "step 2", ...]
}}

Rules:
- Title: clean, readable, properly capitalized
  - Remove "Recipe" suffix
  - Remove marketing adjectives: Amazing, Viral, Best, Perfect, Ultimate, Easy, Quick, Simple, Delicious, etc.
  - Keep only words that describe what the dish actually IS (e.g., "Viral Chuck Roast" -> "Chuck Roast")
- Ingredients:
  - Lines like "Ingredients to make X" or "For the X" are SECTION HEADERS, not ingredients
  - Lines starting with measurements (1 cup, 2 tbsp, 1/2 tsp, etc.) are ingredients
  - Fix OCR errors: "jl" or "Il" at start = "1", fix broken fractions
  - Remove social media garbage ("trust me", "it slaps", hashtags, etc.)
  - Merge broken lines (e.g., "tablespoon butter (for brushing" + "after baking)" = one ingredient)
  - If an ingredient looks like a header (ends with colon, no measurement), make it a section header
- Instructions:
  - Merge fragments that should be one step
  - Remove garbage/OCR artifacts
  - Remove duplicate steps
  - Remove header-only lines (but keep actual instructions)
  - Each step should be complete and actionable"""

    try:
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.2,
            max_tokens=1500,  # Need more for ingredients + instructions
        )
        
        result_text = response.choices[0].message.content.strip()
        
        # Parse JSON response
        result_text = re.sub(r'^```json\s*', '', result_text)
        result_text = re.sub(r'\s*```$', '', result_text)
        
        data = json.loads(result_text)
        
        clean_title = data.get("title", raw_title).strip()
        clean_ingredients = data.get("ingredients", ingredients_sections)
        clean_instructions = data.get("instructions", instructions)

        # Validate ingredients - must be list of dicts with items
        if not isinstance(clean_ingredients, list) or len(clean_ingredients) == 0:
            clean_ingredients = ingredients_sections
        else:
            # Ensure proper structure
            validated_ingredients = []
            for section in clean_ingredients:
                if isinstance(section, dict) and "items" in section:
                    items = [str(item) for item in section["items"] if item]
                    if items:  # Only add sections with actual items
                        validated_ingredients.append({
                            "header": section.get("header"),
                            "items": items
                        })
            if validated_ingredients:
                clean_ingredients = validated_ingredients
            else:
                clean_ingredients = ingredients_sections

        # Validate instructions
        if not isinstance(clean_instructions, list) or len(clean_instructions) == 0:
            clean_instructions = instructions

        return clean_title, clean_ingredients, clean_instructions

    except Exception as e:
        print(f"    Warning: AI cleanup failed: {e}")
        return raw_title, ingredients_sections, instructions


def batch_cleanup_recipes_with_ai(
    recipes: list['Recipe'],
    input_folder: Path,
) -> None:
    """Use OpenAI to clean up titles, fix ingredients and instructions for all recipes."""
    client = get_openai_client()
    if not client:
        print("\nNote: OpenAI not available for AI-powered cleanup")
        return

    # Load cache
    cache = load_recipe_cache(input_folder)
    cache_updated = False

    print(f"\nCleaning up {len(recipes)} recipes with AI (titles, ingredients, instructions)...")

    for recipe in recipes:
        # Create a cache key from filename content hash
        ingredients_flat = []
        for section in recipe.ingredients:
            ingredients_flat.extend(section.items[:5])
        cache_key = f"{recipe.title[:50]}|{','.join(ingredients_flat[:3])}"
        cache_key = re.sub(r'[^\w,|]', '', cache_key.lower())[:100]

        if cache_key in cache:
            # Use cached values
            cached = cache[cache_key]
            recipe.title = cached.get("title", recipe.title)

            # Restore cached ingredients if available
            if "ingredients" in cached:
                recipe.ingredients = [
                    IngredientSection(header=sec.get("header"), items=sec.get("items", []))
                    for sec in cached["ingredients"]
                ]

            # Restore cached instructions if available
            if "instructions" in cached:
                recipe.instructions = [InstructionSection(steps=cached["instructions"])]

            print(f"  {recipe.title}: cached")
        else:
            # Get filename for context (stored during parsing)
            filename = getattr(recipe, '_source_filename', recipe.title)

            # Convert ingredients to list of dicts for AI
            ingredients_sections = [
                {"header": section.header, "items": section.items}
                for section in recipe.ingredients
            ]

            # Flatten instructions
            all_instructions = []
            for section in recipe.instructions:
                all_instructions.extend(section.steps)

            print(f"  {recipe.title[:50]}...: cleaning with AI...")

            clean_title, clean_ingredients, clean_instructions = cleanup_recipe_with_ai(
                raw_title=recipe.title,
                filename=filename,
                ingredients_sections=ingredients_sections,
                instructions=all_instructions,
            )

            recipe.title = clean_title

            # Replace ingredients with cleaned version
            if clean_ingredients:
                recipe.ingredients = [
                    IngredientSection(header=sec.get("header"), items=sec.get("items", []))
                    for sec in clean_ingredients
                ]

            # Replace instructions with cleaned version
            if clean_instructions and clean_instructions != all_instructions:
                recipe.instructions = [InstructionSection(steps=clean_instructions)]

            # Count total ingredients for logging
            total_ingredients = sum(len(sec.get("items", [])) for sec in clean_ingredients)

            # Cache the result
            cache[cache_key] = {
                "title": clean_title,
                "ingredients": clean_ingredients,
                "instructions": clean_instructions,
            }
            cache_updated = True

            print(f"    -> {clean_title} ({total_ingredients} ingredients, {len(clean_instructions)} steps)")

    if cache_updated:
        save_recipe_cache(input_folder, cache)


def generate_recipe_image(recipe_title: str, ingredients: list[IngredientSection], input_folder: Path) -> bytes | None:
    """Use OpenAI DALL-E to generate an image for a recipe without a photo.
    
    Returns PNG image bytes or None if generation fails.
    """
    client = get_openai_client()
    if not client:
        return None
    
    # Check image cache first
    cache_dir = input_folder / "image_cache"
    cache_dir.mkdir(exist_ok=True)
    
    # Create a safe filename from recipe title
    safe_title = re.sub(r'[^\w\s-]', '', recipe_title).strip().replace(' ', '_')[:50]
    cache_file = cache_dir / f"{safe_title}.png"
    
    if cache_file.exists():
        print(f"    Using cached generated image")
        return cache_file.read_bytes()
    
    # Get key ingredients for better image prompt
    key_ingredients = []
    for section in ingredients[:2]:  # First 2 sections
        key_ingredients.extend(section.items[:4])  # First 4 items each
    ingredients_hint = ", ".join(key_ingredients[:6])  # Max 6 ingredients
    
    # Create a professional food photography prompt
    prompt = f"""Professional food photograph of "{recipe_title}".
Beautifully plated, appetizing presentation on a ceramic plate.
Made with: {ingredients_hint}.
Soft natural window light, clean marble or wood surface background.
Overhead 45-degree angle shot, shallow depth of field, magazine quality.
No text, no watermarks, no people."""

    try:
        response = client.images.generate(
            model="dall-e-3",
            prompt=prompt,
            size="1024x1024",
            quality="standard",
            n=1,
        )
        
        # Get the image URL and download it
        image_url = response.data[0].url
        
        import urllib.request
        with urllib.request.urlopen(image_url) as resp:
            image_data = resp.read()
        
        # Save to cache
        cache_file.write_bytes(image_data)
        print(f"    Generated and cached image")
        
        return image_data
        
    except Exception as e:
        print(f"    Warning: Could not generate image: {e}")
        return None


def estimate_nutrition(recipe_title: str, ingredients: list[IngredientSection], servings: str) -> NutritionInfo | None:
    """Use OpenAI to estimate nutritional information per 100g of finished dish."""
    client = get_openai_client()
    if not client:
        return None

    # Flatten ingredients into a simple list
    all_ingredients = []
    for section in ingredients:
        all_ingredients.extend(section.items)

    if not all_ingredients:
        return None

    ingredients_text = "\n".join(f"- {item}" for item in all_ingredients)

    prompt = f"""Estimate the nutritional information per 100g of the finished dish for this recipe.

Recipe: {recipe_title}
{f'Servings: {servings}' if servings else ''}

Ingredients:
{ingredients_text}

Respond with ONLY a JSON object in this exact format (no markdown, no explanation):
{{"calories": <integer>, "protein": <float>, "carbs": <float>, "fat": <float>, "fiber": <float>}}

Use reasonable estimates based on typical nutritional values for these ingredients. All values should be for 100g of the finished, cooked dish."""

    try:
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3,
            max_tokens=100,
        )

        result_text = response.choices[0].message.content.strip()

        # Parse JSON response
        # Remove any markdown code blocks if present
        result_text = re.sub(r'^```json\s*', '', result_text)
        result_text = re.sub(r'\s*```$', '', result_text)

        data = json.loads(result_text)

        return NutritionInfo(
            calories=int(data.get("calories", 0)),
            protein=float(data.get("protein", 0)),
            carbs=float(data.get("carbs", 0)),
            fat=float(data.get("fat", 0)),
            fiber=float(data.get("fiber", 0)),
        )
    except Exception as e:
        print(f"    Warning: Could not estimate nutrition: {e}")
        return None


# =============================================================================
# PDF Parser - Extract data from ReciMe PDFs
# =============================================================================

def is_real_photo(pil_img: PILImage.Image) -> bool:
    """Detect if an image is a real photo vs just text/graphics.
    
    Returns True if the image appears to be an actual photograph.
    """
    # Convert to RGB if needed
    if pil_img.mode != 'RGB':
        pil_img = pil_img.convert('RGB')
    
    img_array = np.array(pil_img)
    
    # Check 1: Color variance - real photos have more color diversity
    # Calculate standard deviation of each channel
    std_r = np.std(img_array[:, :, 0])
    std_g = np.std(img_array[:, :, 1])
    std_b = np.std(img_array[:, :, 2])
    avg_std = (std_r + std_g + std_b) / 3
    
    # Text on white background has very low variance (typically < 30)
    # Real food photos typically have variance > 50
    if avg_std < 40:
        return False
    
    # Check 2: Percentage of near-white pixels
    # Text images are mostly white/light background
    white_threshold = 240
    white_pixels = np.all(img_array > white_threshold, axis=2)
    white_ratio = np.mean(white_pixels)
    
    # If more than 70% of pixels are near-white, probably not a real photo
    if white_ratio > 0.70:
        return False
    
    # Check 3: Color diversity - count unique-ish colors
    # Quantize to reduce noise, then count unique colors
    quantized = (img_array // 32) * 32  # Reduce to ~8 levels per channel
    unique_colors = len(np.unique(quantized.reshape(-1, 3), axis=0))
    
    # Real photos typically have > 100 distinct color clusters
    # Text/graphics typically have < 50
    if unique_colors < 60:
        return False
    
    return True


def extract_recipe_photo(doc: fitz.Document) -> tuple[bytes | None, str]:
    """Extract the recipe photo from the PDF, handling alpha channel.

    ReciMe PDFs render the entire page as image strips. The food photo is
    in the top-left corner of the first strip, roughly 100x100 pixels in
    the original PDF coordinate space.
    """
    if len(doc) == 0:
        return None, "png"

    page = doc[0]
    page_dict = page.get_text("dict")

    # Find the first image block (header with photo + title)
    for block in page_dict.get("blocks", []):
        if block.get("type") == 1:  # Image block
            img_data = block.get("image")
            mask_data = block.get("mask")

            if img_data:
                try:
                    img = PILImage.open(io.BytesIO(img_data))

                    # Apply mask if present
                    if mask_data:
                        mask_img = PILImage.open(io.BytesIO(mask_data))
                        if mask_img.size != img.size:
                            mask_img = mask_img.resize(img.size)
                        if img.mode != 'RGBA':
                            img = img.convert('RGBA')
                        img.putalpha(mask_img.convert('L'))

                    # Create white background
                    if img.mode == 'RGBA':
                        background = PILImage.new('RGB', img.size, (255, 255, 255))
                        background.paste(img, mask=img.split()[3])
                        img = background

                    if img.mode != 'RGB':
                        img = img.convert('RGB')

                    # Auto-trim near-white borders to find the actual photo.
                    # ReciMe embeds the photo in an image strip that may have
                    # internal whitespace/padding around the actual photo.
                    img_array = np.array(img)

                    # Find pixels that are NOT near-white (threshold ~250)
                    # A pixel is "non-white" if any channel is below threshold
                    threshold = 250
                    non_white_mask = np.any(img_array < threshold, axis=2)

                    # Find bounding box of non-white region
                    non_white_rows = np.any(non_white_mask, axis=1)
                    non_white_cols = np.any(non_white_mask, axis=0)

                    if np.any(non_white_rows) and np.any(non_white_cols):
                        row_indices = np.where(non_white_rows)[0]
                        col_indices = np.where(non_white_cols)[0]
                        top = row_indices[0]
                        bottom = row_indices[-1] + 1
                        left = col_indices[0]
                        right = col_indices[-1] + 1

                        # Crop to the non-white bounding box first
                        img = img.crop((left, top, right, bottom))

                    # Now extract the square photo from the trimmed image.
                    # The photo should be in the top-left, roughly square.
                    width, height = img.size
                    # Use 92% of the smaller dimension to get a square crop
                    photo_size = int(min(width, height) * 0.92)
                    if photo_size > 50:
                        img = img.crop((0, 0, photo_size, photo_size))

                    # Apply rounded corners - match the natural top-left corner radius
                    # The original PDF photos have rounded corners; top-left is already natural
                    # We round only the other 3 corners to match
                    w, h = img.size
                    radius = int(min(w, h) * 0.06)  # 6% corner radius to match original

                    # Create a mask - start with full white (visible)
                    mask = PILImage.new('L', (w, h), 255)
                    draw = ImageDraw.Draw(mask)
                    
                    # Round only bottom-left, bottom-right, top-right corners
                    # Top-left already has natural rounding from the original image
                    # Draw black (transparent) corners, then white circles to create rounded effect
                    
                    # Top-right corner
                    draw.rectangle([(w - radius, 0), (w, radius)], fill=0)
                    draw.ellipse([(w - 2*radius, 0), (w, 2*radius)], fill=255)
                    
                    # Bottom-left corner  
                    draw.rectangle([(0, h - radius), (radius, h)], fill=0)
                    draw.ellipse([(0, h - 2*radius), (2*radius, h)], fill=255)
                    
                    # Bottom-right corner
                    draw.rectangle([(w - radius, h - radius), (w, h)], fill=0)
                    draw.ellipse([(w - 2*radius, h - 2*radius), (w, h)], fill=255)

                    # Apply mask: composite onto white background
                    result = PILImage.new('RGB', (w, h), (255, 255, 255))
                    result.paste(img, mask=mask)
                    img = result

                    # Check if this is a real photo or just text/graphics
                    if not is_real_photo(img):
                        return None, "png"
                    
                    output = io.BytesIO()
                    img.save(output, format='PNG')
                    return output.getvalue(), "png"
                except Exception as e:
                    print(f"    Warning: Could not process image: {e}")
                    continue

    return None, "png"


def ocr_pdf_page(page: fitz.Page, dpi: int = 200) -> str:
    """Render a PDF page to image and OCR it.

    Uses pytesseract if available, otherwise falls back to easyocr.
    """
    # Render page to pixmap
    mat = fitz.Matrix(dpi / 72, dpi / 72)
    pix = page.get_pixmap(matrix=mat)

    # Convert to PIL Image
    img = PILImage.frombytes("RGB", [pix.width, pix.height], pix.samples)

    # Try pytesseract first (faster)
    if HAS_TESSERACT:
        try:
            text = pytesseract.image_to_string(img)
            return text
        except Exception as e:
            print(f"    Tesseract OCR error: {e}")

    # Fall back to easyocr
    if HAS_EASYOCR:
        try:
            import numpy as np
            reader = get_easyocr_reader()
            if reader:
                # Convert PIL to numpy array for easyocr
                img_array = np.array(img)
                results = reader.readtext(img_array)
                # Extract text from results, sorted by vertical position
                lines = sorted(results, key=lambda x: (x[0][0][1], x[0][0][0]))
                text = "\n".join([r[1] for r in lines])
                return text
        except Exception as e:
            print(f"    EasyOCR error: {e}")

    return ""


def parse_recime_pdf(pdf_path: Path) -> Recipe:
    """Parse a ReciMe PDF and extract recipe data."""
    doc = fitz.open(pdf_path)

    # Try standard text extraction first
    full_text = ""
    for page in doc:
        page_text = page.get_text()
        if page_text.strip():
            full_text += page_text + "\n"

    # If no text found, use OCR
    if not full_text.strip():
        if HAS_TESSERACT:
            print("    Using Tesseract for text extraction...")
            for page in doc:
                full_text += ocr_pdf_page(page) + "\n"
        else:
            # Try easyocr (lazy import)
            print("    Attempting OCR for text extraction...")
            for page in doc:
                page_text = ocr_pdf_page(page)
                full_text += page_text + "\n"

            if not full_text.strip():
                print("    Warning: Could not extract text. Install Tesseract for better OCR.")
                print("    Windows: https://github.com/UB-Mannheim/tesseract/wiki")

    # Extract photo
    photo_data, photo_ext = extract_recipe_photo(doc)
    doc.close()

    # Parse the text content
    lines = [line.strip() for line in full_text.split("\n") if line.strip()]

    # Find title - combine lines before "Serves" or "Ingredients"
    title = "Untitled Recipe"
    title_parts = []
    for line in lines[:10]:  # Check first 10 lines
        lower = line.lower()
        if lower.startswith("serves") or lower == "ingredients" or lower == "instructions":
            break
        if lower not in ["ingredients", "instructions", "serves:", "yield:"]:
            title_parts.append(line)

    if title_parts:
        # Combine title parts, but stop if we hit something that looks like a section
        raw_title = " ".join(title_parts[:3])  # Max 3 lines for title
        # Clean up common OCR artifacts in title
        raw_title = re.sub(r'^[|\[\]]+\s*', '', raw_title)  # Remove leading |, [, ]
        raw_title = re.sub(r'\s+', ' ', raw_title).strip()
        # Apply comprehensive title normalization
        title = normalize_recipe_title(raw_title)
    
    # Check if title looks garbled - use filename as fallback
    # Detect: Unicode garbage, too short, generic, or suspicious patterns
    has_garbage = bool(re.search(r'[^\x20-\x7E]', title))  # Any non-printable ASCII
    has_suspicious_patterns = bool(
        re.search(r'\s+[.~=:]+\s*$', title) or  # Ends with punctuation garbage
        re.search(r'\s+[a-z]{1,2}\s*$', title) or  # Ends with 1-2 lowercase letters
        re.search(r'^[a-z]\s+[A-Z]', title) or  # Starts with single lowercase
        re.search(r'#[=,]', title) or  # OCR garbage pattern
        re.search(r'["\']\s*[a-z]', title) or  # Quote followed by lowercase (OCR artifact)
        re.search(r'\s+with\s*$', title, re.IGNORECASE) or  # Truncated "with"
        re.search(r'\s+and\s*:\s*$', title, re.IGNORECASE)  # Truncated "and :"
    )
    title_looks_bad = (
        has_garbage or
        has_suspicious_patterns or
        len(title) < 5 or
        title == "Untitled Recipe" or
        re.search(r',\s*\S*$', title) or  # Ends with comma and maybe garbage
        not re.search(r'[a-zA-Z]{3,}', title)  # No word with 3+ letters
    )
    
    if title_looks_bad:
        # Extract clean title from filename
        filename_title = pdf_path.stem  # filename without extension
        # Remove common filename artifacts
        filename_title = re.sub(r'\s*\(print pdf\)\s*', '', filename_title, flags=re.IGNORECASE)
        filename_title = re.sub(r'\s*\(\d+\)\s*$', '', filename_title)  # Remove (1), (2) suffixes
        filename_title = filename_title.strip()
        if filename_title and len(filename_title) >= 3:
            title = filename_title

    # Find servings
    servings = ""
    for line in lines:
        if line.lower().startswith("serves:") or line.lower().startswith("serves "):
            servings = line
            break
        if line.lower().startswith("yield"):
            servings = line
            break

    # Find section boundaries
    ingredients_start = None
    instructions_start = None

    for i, line in enumerate(lines):
        if line.lower() == "ingredients":
            ingredients_start = i
        elif line.lower() == "instructions":
            instructions_start = i

    # Parse ingredients
    ingredients = []
    if ingredients_start is not None:
        end = instructions_start if instructions_start else len(lines)
        current_section = IngredientSection()

        for line in lines[ingredients_start + 1:end]:
            if line.lower() == "ingredients":
                continue
            if is_ingredient_subsection_header(line, title):
                if current_section.items:
                    ingredients.append(current_section)
                current_section = IngredientSection(header=line.rstrip(':'))
            else:
                current_section.items.append(line)

        if current_section.items or current_section.header:
            ingredients.append(current_section)

        # Clean up ingredient text for each section and filter garbage
        for section in ingredients:
            # First join broken lines (unclosed parentheses)
            section.items = join_broken_ingredient_lines(section.items)
            # Then clean OCR errors and filter garbage
            cleaned_items = []
            for item in section.items:
                item = clean_ingredient_text(item)
                if not is_garbage_ingredient(item):
                    cleaned_items.append(item)
            section.items = cleaned_items

    # Parse instructions
    instructions = []
    if instructions_start is not None:
        # Get instruction text preserving paragraph breaks
        # First, get the raw text after "Instructions" header
        # We need to re-extract preserving blank lines

        # Find "Instructions" in full_text and get everything after
        instructions_match = re.search(r'\bInstructions\b', full_text, re.IGNORECASE)
        if instructions_match:
            instruction_raw = full_text[instructions_match.end():]
        else:
            # Fallback: use the lines we already have
            instruction_raw = "\n".join(lines[instructions_start + 1:])

        # Split by blank lines (double newlines = paragraph breaks)
        # This preserves the natural step boundaries from the PDF layout
        paragraphs = re.split(r'\n\s*\n', instruction_raw)
        paragraphs = [p.strip() for p in paragraphs if p.strip()]

        # Rejoin with special marker to preserve paragraph boundaries
        instruction_text = " ||PARA|| ".join(paragraphs)

        # Only match full section headers (not single words that appear in text)
        section_headers = [
            "Feed Your Starter",
            "Make the Dough",
            "Make the Batter",
            "Prepare the",
            "Assembly",
            "To Serve",
            "For the",
            "Quick Method",
            "Overnight Method",
            "Same Day Method",
            "Day Before",
            "Night Before",
            "Morning Of",
            "Day Of",
        ]

        # Build pattern for section headers (must be preceded by space/start and followed by content)
        header_pattern = re.compile(
            r'(?:^|\s)(' + '|'.join(re.escape(h) for h in section_headers) + r')(?:\s|$)',
            re.IGNORECASE
        )

        # Find all header positions
        header_matches = list(header_pattern.finditer(instruction_text))

        # Split text by headers
        raw_sections = []
        last_end = 0

        for match in header_matches:
            # Add text before this header as content
            before_text = instruction_text[last_end:match.start()].strip()
            if before_text:
                raw_sections.append(("content", before_text))
            # Add the header
            raw_sections.append(("header", match.group(1).strip()))
            last_end = match.end()

        # Add remaining text
        remaining = instruction_text[last_end:].strip()
        if remaining:
            raw_sections.append(("content", remaining))

        # Now parse each content section into steps
        current_section = InstructionSection()

        for section_type, text in raw_sections:
            if section_type == "header":
                if current_section.steps or current_section.header:
                    instructions.append(current_section)
                current_section = InstructionSection(header=text)
            else:
                # Check if text has time markers (AM/PM patterns)
                has_time_markers = bool(re.search(
                    r'\d{1,2}(?::\d{2})?\s*(?:AM|PM)',
                    text,
                    re.IGNORECASE
                ))

                # Use paragraph splitting ONLY if:
                # 1. Text has paragraph markers, AND
                # 2. No time markers (time markers = more complex step structure)
                if " ||PARA|| " in text and not has_time_markers:
                    # Remove any leftover ||PARA|| markers and split
                    para_parts = text.split(" ||PARA|| ")
                    for para in para_parts:
                        # Clean up leading step numbers/artifacts
                        step_text = para.strip()
                        step_text = re.sub(r'^(\d+)\.\s*', '', step_text)  # "1. "
                        step_text = re.sub(r'^[|.]+\s*', '', step_text)  # Leading "|" or "."
                        step_text = re.sub(r'^\\+', '', step_text)  # Leading backslash
                        step_text = re.sub(r'\s+', ' ', step_text).strip()
                        step_text = clean_instruction_text(step_text)
                        
                        # Check if this looks like a section header
                        if re.match(r'^[A-Z][a-z]+\s+(Method|Before|Of|After):?$', step_text, re.IGNORECASE):
                            # Treat as header
                            if current_section.steps or current_section.header:
                                instructions.append(current_section)
                            current_section = InstructionSection(header=step_text.rstrip(':'))
                        elif is_valid_instruction_step(step_text):
                            current_section.steps.append(step_text)
                else:
                    # Remove paragraph markers for time-based parsing
                    text = text.replace(" ||PARA|| ", " ").replace("||PARA||", " ")
                    # Fallback: Find step boundaries based on time markers OR numbered steps
                    step_boundaries = []

                    # Pattern 1: Time at start of section (e.g., "7:30 AM Melt")
                    start_time_pattern = re.compile(
                        r'^(\d{1,2}(?::\d{2})?\s*(?:AM|PM))\s+([A-Z])',
                        re.IGNORECASE
                    )

                    # Pattern 2: Step number followed by time (e.g., "1. | 8PM" or "1. 8PM")
                    numbered_time_pattern = re.compile(
                        r'(\d+)\.\s*\|?\s*(\d{1,2}(?::\d{2})?\s*(?:AM|PM))',
                        re.IGNORECASE
                    )

                    # Pattern 3: Mid-text time markers (e.g., "| 8 AM", ". 9 AM", "(6 4PM")
                    mid_time_pattern = re.compile(
                        r'(?:\s*[|.]\s*|\(\d\s*)(\d{1,2}(?::\d{2})?\s*(?:AM|PM))\s+([A-Z][a-z]+)',
                        re.IGNORECASE
                    )

                    # Pattern 4: Pure numbered steps (no time markers) - "2." or "3." in text
                    numbered_step_pattern = re.compile(
                        r'(?:^|[.\s])(\d{1,2})[.\s]+(?=[A-Z\\])',
                    )

                    # Pattern 5: OCR artifact "| " at start (often "1" misread as "|")
                    pipe_start_pattern = re.compile(r'^\|\s+[A-Z]')

                    # Check for time at very start
                    if start_time_pattern.match(text):
                        step_boundaries.append(0)

                    # Check for numbered step with time at start
                    if numbered_time_pattern.match(text):
                        step_boundaries.append(0)

                    # Check for pipe at start (OCR'd "1")
                    if pipe_start_pattern.match(text):
                        step_boundaries.append(0)

                    # Find mid-text time markers
                    for match in mid_time_pattern.finditer(text):
                        step_boundaries.append(match.start())

                    # Find numbered steps (only if no time markers found)
                    if not step_boundaries or len(step_boundaries) <= 1:
                        for match in numbered_step_pattern.finditer(text):
                            pos = match.start()
                            if pos > 0:
                                step_boundaries.append(pos)

                    if step_boundaries:
                        step_boundaries = sorted(set(step_boundaries))

                        for i, start in enumerate(step_boundaries):
                            end = step_boundaries[i + 1] if i + 1 < len(step_boundaries) else len(text)
                            step_text = text[start:end].strip()

                            # Clean up leading artifacts
                            step_text = re.sub(r'^(\d+)\.\s*\|?\s*', '', step_text)
                            step_text = re.sub(r'^[|.]+\s*', '', step_text)
                            step_text = re.sub(r'^\(\d+\s*', '', step_text)
                            step_text = re.sub(r'^(\d{1,2})[.\s]+', '', step_text)
                            step_text = re.sub(r'\s*[|.]\s*$', '', step_text)
                            step_text = re.sub(r'\s+', ' ', step_text).strip()
                            step_text = clean_instruction_text(step_text)

                            # Check if this looks like a section header
                            if re.match(r'^[A-Z][a-z]+\s+(Method|Before|Of|After):?$', step_text, re.IGNORECASE):
                                if current_section.steps or current_section.header:
                                    instructions.append(current_section)
                                current_section = InstructionSection(header=step_text.rstrip(':'))
                            elif is_valid_instruction_step(step_text):
                                current_section.steps.append(step_text)
                    else:
                        clean_text = re.sub(r'\s+', ' ', text).strip()
                        clean_text = clean_instruction_text(clean_text)
                        if is_valid_instruction_step(clean_text):
                            current_section.steps.append(clean_text)

        if current_section.steps or current_section.header:
            instructions.append(current_section)

    return Recipe(
        title=title,
        servings=servings,
        photo=photo_data,
        photo_ext=photo_ext,
        ingredients=ingredients,
        instructions=instructions,
    )


def is_ingredient_subsection_header(line: str, recipe_title: str = "") -> bool:
    """Detect if a line is an ingredient subsection header."""
    # Subsection headers are typically short, title-case, and don't contain measurements
    if len(line) > 80:
        return False
    
    # Lines ending with colon are often headers
    if line.rstrip().endswith(':'):
        # But not if they have measurements
        if not re.search(r'\d+\s*(cup|tablespoon|teaspoon|oz|g|lb|ml|tsp|tbsp)', line, re.IGNORECASE):
            return True
    
    # If line matches or contains the recipe title, it's a header
    if recipe_title and len(line) > 5:
        title_words = set(recipe_title.lower().split())
        line_words = set(line.lower().replace(':', '').split())
        # If more than half the title words appear in the line, it's probably a header
        if len(title_words & line_words) >= len(title_words) * 0.5:
            return True
    
    # Check for measurement indicators (not a header)
    measurement_patterns = [
        r"\d+\s*(cup|tablespoon|teaspoon|oz|g|lb|ml|tsp|tbsp)",
        r"\d+/\d+",
        r"^\d+\s+",
    ]
    for pattern in measurement_patterns:
        if re.search(pattern, line, re.IGNORECASE):
            return False
    
    # Headers typically contain certain keywords
    header_keywords = ["ingredients", "for the", "for ", "to make"]
    for keyword in header_keywords:
        if keyword in line.lower():
            return True
    
    return False


def is_instruction_subsection_header(line: str) -> bool:
    """Detect if a line is an instruction subsection header."""
    # Subsection headers are typically short and imperative or descriptive
    if len(line) > 40:
        return False
    # Headers don't start with time patterns like "8 PM" or "7:30 AM"
    if re.match(r"^\d+[:\s]?\d*\s*(AM|PM|am|pm)", line):
        return False
    # Headers are typically title case and action-oriented
    header_patterns = [
        r"^(Make|Prepare|Cook|Bake|Mix|Assemble|Serve|Feed|Form|Shape|Rise|Rest)",
        r"^(The|Your|Final)\s+\w+",
    ]
    for pattern in header_patterns:
        if re.match(pattern, line, re.IGNORECASE):
            return True
    return False


def clean_ingredient_text(text: str) -> str:
    """Clean up common OCR errors in ingredient text."""
    # Fix "[2" -> "1/2" (OCR misreads "1/" as "[")
    text = re.sub(r'^\[(\d)', r'1/\1', text)
    
    # Fix "jl" or "J1" or "ji" at start -> "1" (OCR misreads "1")
    text = re.sub(r'^[jJ][lLiI1]\s+', '1 ', text)
    
    # Fix "Il" or "ll" at start -> "1" (OCR misreads "1")  
    text = re.sub(r'^[Il][lI]\s+', '1 ', text)

    # Fix "cup (" at start -> "1 cup (" (missing leading digit)
    text = re.sub(r'^(cup|tablespoon|teaspoon)\s*\(', r'1 \1 (', text, flags=re.IGNORECASE)

    # Fix standalone measurement without quantity at start of line
    text = re.sub(r'^(cups?|tablespoons?|teaspoons?|tsp|tbsp)\b', r'1 \1', text, flags=re.IGNORECASE)

    return text


def is_garbage_ingredient(text: str) -> bool:
    """Check if text is garbage that shouldn't be an ingredient."""
    text_lower = text.lower()
    
    # Social media captions and non-ingredients
    garbage_patterns = [
        r'trust me',
        r'it slaps',
        r'so good',
        r'you\'ll love',
        r'best ever',
        r'my favorite',
        r'click here',
        r'link in bio',
        r'follow me',
        r'subscribe',
        r'check out',
        r'swipe',
        r'save this',
        r'bookmark',
        r'@\w+',  # Social media handles
        r'#\w+',  # Hashtags
        r'www\.',
        r'http',
    ]
    
    for pattern in garbage_patterns:
        if re.search(pattern, text_lower):
            return True
    
    # Too short to be a real ingredient
    if len(text) < 3:
        return True
    
    # Just punctuation or numbers
    if re.match(r'^[\d\s\.,;:!?\-]+$', text):
        return True
    
    return False


def clean_instruction_text(text: str) -> str:
    """Clean up common OCR errors in instruction text."""
    # Fix leading bracket artifacts
    text = re.sub(r'^[\[\]|]+\s*', '', text)
    # Fix leading parenthesis with number or letter (e.g., ") In a" or "S) Cook")
    text = re.sub(r'^[)\]]\s*', '', text)
    text = re.sub(r'^[A-Z0-9]\)\s*', '', text)
    # Fix leftover step numbers at start in various formats
    text = re.sub(r'^\d+\s+(?=[A-Z])', '', text)  # "2 In a"
    text = re.sub(r'^\(\d+\)\s*', '', text)  # "(2) In a"
    text = re.sub(r'^\d+\.\s*', '', text)  # "4. Let rest"
    # Fix merged "In a" -> "Ina" (common OCR error)
    text = re.sub(r'\bIna\b', 'In a', text)
    # Fix merged "\In" or "\\In"
    text = re.sub(r'^\\+In\s*a?\b', 'In a', text)
    # Fix "roam" -> "room" (common OCR error)
    text = re.sub(r'\broam\b', 'room', text)
    # Remove leading single characters that are OCR artifacts
    text = re.sub(r'^[a-z]\s+(?=[A-Z])', '', text)
    return text


def normalize_recipe_title(title: str) -> str:
    """Normalize a recipe title by removing OCR artifacts, extra punctuation, and descriptions.
    
    Examples:
        "- Sourdough Brioche - Soft, airy, and buttery. Perfect for French | toast ©" 
        -> "Sourdough Brioche"
        
        "77% Honey Garlic Salmon (The Ey Best Recipe!)"
        -> "Honey Garlic Salmon"
        
        "5 Ingredient Black Bean Brownie Balls"
        -> "5 Ingredient Black Bean Brownie Balls"  (preserved - meaningful number)
    """
    if not title:
        return "Untitled Recipe"
    
    # Remove common OCR artifacts at start (but NOT numbers followed by words like "Ingredient")
    title = re.sub(r'^[\s\-_|<>=~@#$%^&*\[\]{}()\'"©®™�\x00-\x1f]+', '', title)
    
    # Remove leading single lowercase letter followed by space (OCR artifact)
    title = re.sub(r'^[a-z]\s+', '', title)
    
    # Remove leading garbage like "oe )" or "wre " (garbled text)
    title = re.sub(r'^[a-z]{1,3}\s*[)\]>]+\s*', '', title)
    title = re.sub(r'^[a-z]{1,4}\s+(?=[A-Z])', '', title)
    
    # If title starts with garbage character followed by space and "Ingredient", 
    # the garbage is likely a misread number - try to extract from filename context
    title = re.sub(r'^[^a-zA-Z0-9]+\s*(?=Ingredient)', '', title)
    
    # Remove percentage prefixes (e.g., "77%") but NOT plain numbers followed by meaningful words
    title = re.sub(r'^\d+%\s*', '', title)
    
    # Remove stray numbers at the very start ONLY if followed by non-letter or another number
    # This preserves "5 Ingredient" but removes "77 Honey" or "4 >" patterns
    title = re.sub(r'^(\d+)\s+(?=\d|[^a-zA-Z])', '', title)
    
    # Remove emoji-like patterns and special Unicode throughout
    title = re.sub(r'[©®™�]+', '', title)
    
    # Remove HTML-like tags
    title = re.sub(r'<[^>]+>', '', title)
    
    # Remove common OCR garbage patterns throughout
    title = re.sub(r'\s*,\s*�nd\s*\d*', '', title)  # ", �nd 4" garbage
    title = re.sub(r'\s*#[=,]+\s*', ' ', title)  # "#=," garbage
    title = re.sub(r'\s*[.]\s*~\s*', ' ', title)  # ". ~" garbage
    title = re.sub(r'\s*:\s*~\s*', '', title)  # ": ~" garbage  
    title = re.sub(r'\s+ee\s*:\s*', ' ', title)  # "ee:" garbage
    title = re.sub(r'\s+ee\s*$', '', title)  # trailing "ee"
    title = re.sub(r'\s*=\s*$', '', title)  # trailing "="
    title = re.sub(r'\s*~\s*$', '', title)  # trailing "~"
    title = re.sub(r'\s+_\s+', ' ', title)  # isolated underscores
    title = re.sub(r'\s+>\s+', ' ', title)  # isolated >
    title = re.sub(r'\s+:\s+(?=[A-Z])', ' ', title)  # " : " before word
    title = re.sub(r'\s+\d+[a-z]\s*$', '', title)  # trailing "23h" etc
    title = re.sub(r'\s+[)\]]+\s*$', '', title)  # Trailing ) or ]
    title = re.sub(r'^\s*[(\[]+\s*', '', title)  # Leading ( or [
    
    # Remove trailing descriptions after common delimiters
    # Split on " - " (dash with spaces) and take first meaningful part
    parts = re.split(r'\s+[-–—]\s+', title)
    if parts and len(parts[0]) > 3:
        title = parts[0]
    
    # Remove trailing parenthetical descriptions
    title = re.sub(r'\s*\([^)]*\)\s*$', '', title)
    
    # Remove trailing pipe and everything after
    title = re.sub(r'\s*\|.*$', '', title)
    
    # Remove trailing sentences (period followed by capital letter and more text)
    title = re.sub(r'\.\s+[A-Z][^.]*$', '', title)
    
    # Remove "Serves: X" if it got included
    title = re.sub(r'\s*[|]?\s*Serves?:?\s*\d+.*$', '', title, flags=re.IGNORECASE)
    
    # Remove trailing punctuation and whitespace
    title = re.sub(r'[\s\-_|.,;:!?\'")+\]~=]+$', '', title)
    
    # Remove leading artifacts that might remain  
    title = re.sub(r'^[\s\-_|.,;:!?\[\]{}()+\'"]+', '', title)
    
    # Remove isolated single characters/numbers at the end (OCR artifacts)
    title = re.sub(r'\s+[a-zA-Z0-9]\s*$', '', title)
    
    # Normalize whitespace
    title = re.sub(r'\s+', ' ', title).strip()
    
    # If title is too short or empty, return generic
    if len(title) < 3:
        return "Untitled Recipe"
    
    return title


def is_valid_instruction_step(text: str) -> bool:
    """Check if text is a valid instruction step (not just a fragment or header)."""
    if not text:
        return False
    
    # Too short to be a real step
    if len(text) < 10:
        return False
    
    # Just a single word
    if len(text.split()) < 2:
        return False
    
    # Looks like a method header (e.g., "Quick Method:", "Overnight Method:")
    if re.match(r'^[A-Z][a-z]+\s+Method:?$', text, re.IGNORECASE):
        return False
    
    # Just a time reference
    if re.match(r'^(Night|Morning|Evening)\s+(Before|Of|After):?$', text, re.IGNORECASE):
        return False
    
    return True


def join_broken_ingredient_lines(items: list[str]) -> list[str]:
    """Join ingredient lines that were incorrectly split."""
    if not items:
        return items

    result = []
    i = 0
    while i < len(items):
        current = items[i]

        # Check if this line has an unclosed parenthesis
        open_parens = current.count('(') - current.count(')')

        # Join following lines until parentheses are balanced
        while open_parens > 0 and i + 1 < len(items):
            i += 1
            next_line = items[i]
            current = current + " " + next_line
            open_parens = current.count('(') - current.count(')')

        result.append(current)
        i += 1

    return result


# =============================================================================
# Custom Flowables
# =============================================================================

class StepNumber(Flowable):
    """A styled circular step number badge."""

    def __init__(self, number, size=18):
        Flowable.__init__(self)
        self.number = number
        self.size = size
        self.width = size
        self.height = size

    def draw(self):
        # Draw filled circle
        self.canv.setFillColor(ACCENT_COLOR)
        self.canv.circle(self.size / 2, self.size / 2, self.size / 2, fill=1, stroke=0)

        # Draw number in white
        self.canv.setFillColor(colors.white)
        self.canv.setFont('Helvetica-Bold', self.size * 0.55)
        text = str(self.number)
        text_width = self.canv.stringWidth(text, 'Helvetica-Bold', self.size * 0.55)
        self.canv.drawString(
            (self.size - text_width) / 2,
            self.size * 0.28,
            text
        )


class NutritionBar(Flowable):
    """A styled nutrition information display."""

    def __init__(self, nutrition: NutritionInfo, width=4.0*inch):
        Flowable.__init__(self)
        self.nutrition = nutrition
        self.bar_width = width
        self.width = width
        self.height = 0.5 * inch  # Restored original height

    def draw(self):
        n = self.nutrition
        h = self.height
        w = self.bar_width

        # Background rounded rectangle
        self.canv.setFillColor(colors.HexColor('#faf7f5'))
        self.canv.setStrokeColor(colors.HexColor('#e8e0db'))
        self.canv.roundRect(0, 0, w, h, 4, fill=1, stroke=1)

        # Vertical centering
        value_y = h / 2 + 1  # Numbers slightly above center
        label_y = h / 2 - 11  # Labels below center

        # 5 columns evenly distributed: calories, protein, carbs, fat, fiber
        num_cols = 5
        col_width = w / num_cols
        
        items = [
            (f"{n.calories}", "kcal/100g", None),
            (f"{n.protein:.0f}g", "protein", ACCENT_COLOR),
            (f"{n.carbs:.0f}g", "carbs", colors.HexColor('#4a90a4')),
            (f"{n.fat:.0f}g", "fat", colors.HexColor('#d4a574')),
            (f"{n.fiber:.0f}g", "fiber", colors.HexColor('#7eb36a')),
        ]

        for i, (value, label, dot_color) in enumerate(items):
            # Center of this column
            cx = col_width * i + col_width / 2
            
            if dot_color:
                # Draw dot to the left of value
                dot_x = cx - 18
                self.canv.setFillColor(dot_color)
                self.canv.circle(dot_x, value_y + 3, 2.5, fill=1, stroke=0)
                text_x = dot_x + 6
            else:
                # Calories - no dot, center the text
                text_x = cx - 12

            # Value
            self.canv.setFillColor(TEXT_COLOR)
            self.canv.setFont(BODY_FONT_BOLD, 11)
            self.canv.drawString(text_x, value_y, value)

            # Label (centered under value)
            self.canv.setFillColor(TEXT_COLOR_MUTED)
            self.canv.setFont(BODY_FONT, 6)
            label_width = self.canv.stringWidth(label, BODY_FONT, 6)
            if dot_color:
                self.canv.drawString(text_x, label_y, label)
            else:
                self.canv.drawString(text_x, label_y, label)


import random


class PhotoMontageStrip(Flowable):
    """A playful photo montage strip with scattered, rotated polaroid-style images on a decorative backdrop."""

    def __init__(self, image_paths: list[Path], strip_width: float, strip_height: float, seed: int = None, show_backdrop: bool = True):
        Flowable.__init__(self)
        self.image_paths = image_paths[:6]  # Allow up to 6 images
        self.strip_width = strip_width
        self.strip_height = strip_height
        self.width = strip_width
        self.height = strip_height
        self.seed = seed if seed is not None else hash(str(image_paths))
        self.frame_radius = 10  # Consistent radius for frame and photo
        self.show_backdrop = show_backdrop  # Control whether to show decorative backdrop

    def _create_rounded_image(self, pil_img: PILImage.Image, radius: int) -> PILImage.Image:
        """Apply rounded corners to a PIL image with white corners (matching frame)."""
        if pil_img.mode != 'RGBA':
            pil_img = pil_img.convert('RGBA')

        w, h = pil_img.size

        # Create antialiased mask at 4x resolution for smoother edges
        scale = 4
        mask_size = (w * scale, h * scale)
        mask = PILImage.new('L', mask_size, 0)
        draw = ImageDraw.Draw(mask)
        draw.rounded_rectangle([(0, 0), (mask_size[0] - 1, mask_size[1] - 1)], radius=radius * scale, fill=255)

        # Downsample mask for antialiasing
        mask = mask.resize((w, h), PILImage.Resampling.LANCZOS)

        # Create output with WHITE background (matches frame) so corners blend perfectly
        result = PILImage.new('RGBA', (w, h), (255, 255, 255, 255))
        result.paste(pil_img, mask=mask)
        return result

    def _draw_decorative_backdrop(self, canvas):
        """Draw a decorative strip/ribbon connecting the photos."""
        c = canvas
        
        # Draw a subtle warm-toned ribbon/strip across the montage area
        ribbon_height = self.strip_height * 0.28
        ribbon_y = self.strip_height * 0.36
        
        c.saveState()
        
        # Outer soft glow - very subtle
        c.setFillColor(colors.HexColor('#f0e8e0'))
        c.roundRect(-15, ribbon_y - ribbon_height * 0.6, 
                   self.strip_width + 30, ribbon_height * 1.2, 
                   20, fill=1, stroke=0)
        
        # Main ribbon body - subtle warm cream
        c.setFillColor(colors.HexColor('#f8f4f0'))
        c.roundRect(-8, ribbon_y - ribbon_height * 0.45, 
                   self.strip_width + 16, ribbon_height * 0.9, 
                   16, fill=1, stroke=0)
        
        # Decorative border lines on ribbon (subtle dashed)
        c.setStrokeColor(colors.HexColor('#e0d8d0'))
        c.setLineWidth(1)
        c.setDash([6, 4])
        c.line(20, ribbon_y + ribbon_height * 0.35, 
               self.strip_width - 20, ribbon_y + ribbon_height * 0.35)
        c.line(20, ribbon_y - ribbon_height * 0.35, 
               self.strip_width - 20, ribbon_y - ribbon_height * 0.35)
        c.setDash([])
        
        c.restoreState()

    def _add_shadow(self, canvas, x, y, w, h, rotation, border):
        """Draw a subtle drop shadow behind an image frame."""
        canvas.saveState()
        canvas.translate(x + 4, y - 4)
        canvas.rotate(rotation)
        # Soft shadow
        canvas.setFillColor(colors.HexColor('#00000018'))
        canvas.roundRect(-w/2 - border - 2, -h/2 - border - 2, 
                        w + border*2 + 4, h + border*2 + 4, 
                        self.frame_radius + 2, fill=1, stroke=0)
        canvas.restoreState()

    def draw(self):
        if not self.image_paths:
            return

        c = self.canv
        rng = random.Random(self.seed)

        # Draw decorative backdrop first (if enabled)
        if self.show_backdrop:
            self._draw_decorative_backdrop(c)

        # Calculate image placements
        num_images = len(self.image_paths)
        if num_images == 0:
            return

        # Pre-designed layouts for specific photo counts (optimized for 3-4 photos)
        # Each layout: list of (x_fraction, y_fraction, size_factor, rotation) tuples
        layouts = {
            1: [  # Single photo - centered, large
                (0.50, 0.50, 0.70, 0),
            ],
            2: [  # Two photos - diagonal arrangement
                (0.32, 0.62, 0.55, -6),
                (0.68, 0.38, 0.60, 5),
            ],
            3: [  # Three photos - asymmetric triangle
                (0.22, 0.42, 0.52, -8),
                (0.52, 0.62, 0.58, 4),
                (0.78, 0.35, 0.48, 7),
            ],
            4: [  # Four photos - dynamic cascade
                (0.18, 0.58, 0.48, -6),
                (0.40, 0.38, 0.54, 5),
                (0.62, 0.65, 0.50, -4),
                (0.85, 0.45, 0.52, 8),
            ],
            5: [  # Five photos - wave pattern
                (0.14, 0.45, 0.44, -5),
                (0.32, 0.62, 0.48, 6),
                (0.50, 0.38, 0.52, -3),
                (0.68, 0.58, 0.46, 4),
                (0.86, 0.42, 0.50, -6),
            ],
            6: [  # Six photos - two rows offset
                (0.14, 0.35, 0.42, -4),
                (0.30, 0.60, 0.44, 5),
                (0.46, 0.40, 0.46, -6),
                (0.62, 0.65, 0.42, 3),
                (0.78, 0.38, 0.44, 7),
                (0.92, 0.55, 0.40, -5),
            ],
        }
        
        # Get layout for this number of images (default to 4 if more)
        layout = layouts.get(num_images, layouts[min(num_images, 6)])
        
        # Prepare image data
        image_data = []
        for i, img_path in enumerate(self.image_paths):
            if i >= len(layout):
                break
                
            try:
                pil_img = PILImage.open(img_path)

                # Fix EXIF orientation (handle rotated photos from phones/cameras)
                from PIL import ImageOps
                pil_img = ImageOps.exif_transpose(pil_img)

                # Convert to RGB if needed
                if pil_img.mode in ('RGBA', 'LA', 'P'):
                    background = PILImage.new('RGB', pil_img.size, (255, 255, 255))
                    if pil_img.mode == 'P':
                        pil_img = pil_img.convert('RGBA')
                    if 'A' in pil_img.mode:
                        background.paste(pil_img, mask=pil_img.split()[-1])
                    else:
                        background.paste(pil_img)
                    pil_img = background
                elif pil_img.mode != 'RGB':
                    pil_img = pil_img.convert('RGB')

                # Crop to square from center
                w, h = pil_img.size
                crop_size = min(w, h)
                left = (w - crop_size) // 2
                top = (h - crop_size) // 2
                pil_img = pil_img.crop((left, top, left + crop_size, top + crop_size))

                # Get layout parameters for this image
                x_frac, y_frac, size_factor, base_rotation = layout[i]
                
                # Calculate size with slight random variation
                img_size = self.strip_height * (size_factor + rng.uniform(-0.03, 0.03))
                
                # Resize for quality
                target_px = int(img_size * 2.5)
                pil_img = pil_img.resize((target_px, target_px), PILImage.Resampling.LANCZOS)

                # Rotation with slight randomness
                rotation = base_rotation + rng.uniform(-2, 2)

                # Position from layout with tiny random offset
                x_base = self.strip_width * x_frac + rng.uniform(-8, 8)
                y_offset = self.strip_height * y_frac + rng.uniform(-5, 5)

                image_data.append({
                    'img': pil_img,
                    'x': x_base,
                    'y': y_offset,
                    'size': img_size,
                    'rotation': rotation,
                    'z_order': i,  # Simple left-to-right ordering
                })
            except Exception as e:
                print(f"    Warning: Could not load montage image {img_path.name}: {e}")
                continue

        # Sort by z_order for layering (back to front)
        image_data.sort(key=lambda d: d['z_order'])

        # Draw images
        border = 6  # Frame border thickness

        for data in image_data:
            pil_img = data['img']
            x = data['x']
            y = data['y']
            size = data['size']
            rotation = data['rotation']

            # Convert PIL to ReportLab (no rounded corners - frame will cover edges)
            img_buffer = io.BytesIO()
            pil_img.save(img_buffer, format='PNG')
            img_buffer.seek(0)

            # Draw shadow first
            self._add_shadow(c, x, y, size, size, rotation, border)

            # Draw image with rotation
            c.saveState()
            c.translate(x, y)
            c.rotate(rotation)

            # Draw white polaroid-style border/frame with matching radius
            c.setFillColor(colors.white)
            c.roundRect(-size/2 - border, -size/2 - border,
                       size + border*2, size + border*2,
                       self.frame_radius, fill=1, stroke=0)

            # Create a clipping path for the image area (rounded rectangle)
            p = c.beginPath()
            p.roundRect(-size/2, -size/2, size, size, self.frame_radius)
            c.clipPath(p, stroke=0, fill=0)

            # Draw the image centered (will be clipped to rounded rectangle)
            c.drawImage(ImageReader(img_buffer), -size/2, -size/2,
                       width=size, height=size)

            c.restoreState()


class CoverPage(Flowable):
    """A full-page cover with title and photo montage."""

    def __init__(self, title, page_width, page_height, cover_images: list[Path] = None):
        Flowable.__init__(self)
        self.title = title
        self.page_width = page_width
        self.page_height = page_height
        self.cover_images = cover_images or []
        self.width = page_width
        self.height = page_height

    def _draw_curved_text(self, canvas, text, center_x, center_y, font_name, font_size, curve_amount=0.08):
        """Draw text on a smooth downward arc with proper character rotation.

        Args:
            canvas: ReportLab canvas
            text: Text to draw
            center_x: X coordinate of text center
            center_y: Y coordinate of arc top
            font_name: Font name
            font_size: Font size
            curve_amount: Arc intensity (0.20 = gentle downward curve)
        """
        import math

        canvas.setFont(font_name, font_size)
        text_width = canvas.stringWidth(text, font_name, font_size)

        if curve_amount <= 0:
            # Straight line fallback
            canvas.drawString(center_x - text_width/2, center_y, text)
            return

        # Calculate radius for a downward arc (like a smile)
        # Larger radius = gentler curve
        radius = text_width / (2 * curve_amount)

        # Calculate total arc angle based on text width and radius
        total_arc_angle = 2 * math.asin(min(text_width / (2 * radius), 1.0))

        # For downward arc (smile): circle center is BELOW the text
        # Characters sit on the TOP of the circle (angles near 0)
        circle_center_y = center_y - radius

        # Calculate cumulative character widths to properly space along arc
        char_widths = [canvas.stringWidth(char, font_name, font_size) for char in text]

        # Position each character along the arc
        cumulative_width = 0
        for i, char in enumerate(text):
            char_width = char_widths[i]

            # Find the angle for this character's center position
            # width_fraction goes from 0 (left) to 1 (right)
            width_fraction = (cumulative_width + char_width / 2) / text_width

            # For top of circle (downward arc):
            # Leftmost char: angle = -total_arc_angle/2 (top-left)
            # Center char: angle = 0 (top center)
            # Rightmost char: angle = +total_arc_angle/2 (top-right)
            char_angle = -total_arc_angle / 2 + width_fraction * total_arc_angle

            # Calculate position on the circle (sin for x-offset, cos for y-offset from top)
            x_pos = center_x + radius * math.sin(char_angle)
            y_pos = circle_center_y + radius * math.cos(char_angle)

            # Calculate rotation to make character tangent to circle
            # At top of circle, tangent is horizontal, rotates as we move along arc
            rotation_deg = math.degrees(char_angle)

            # Draw the character
            canvas.saveState()
            canvas.translate(x_pos, y_pos)
            canvas.rotate(rotation_deg)
            canvas.drawString(-char_width / 2, 0, char)
            canvas.restoreState()

            cumulative_width += char_width

    def draw(self):
        c = self.canv

        # Elegant cover page with restored design elements
        c.saveState()

        # Warm light background
        c.setFillColor(colors.HexColor('#fefdfb'))
        c.rect(0, 0, self.page_width, self.page_height, fill=1, stroke=0)

        # Decorative accent elements around the perimeter
        # Top left circle - moved much higher to avoid text
        c.setFillColor(colors.HexColor('#f0e6dc'))
        c.circle(self.page_width * 0.08, self.page_height * 0.96, 85, fill=1, stroke=0)

        # Bottom right circle - larger
        c.circle(self.page_width * 0.92, self.page_height * 0.08, 120, fill=1, stroke=0)

        # Additional smaller accent circles around perimeter
        c.setFillColor(colors.HexColor('#f5ebe3'))
        c.circle(self.page_width * 0.92, self.page_height * 0.92, 50, fill=1, stroke=0)
        c.circle(self.page_width * 0.05, self.page_height * 0.50, 40, fill=1, stroke=0)
        c.circle(self.page_width * 0.95, self.page_height * 0.40, 45, fill=1, stroke=0)

        # Small decorative dots in corners
        c.setFillColor(ACCENT_COLOR_LIGHT)
        c.circle(self.page_width * 0.03, self.page_height * 0.03, 15, fill=1, stroke=0)
        c.circle(self.page_width * 0.97, self.page_height * 0.97, 18, fill=1, stroke=0)

        # Title positioning (2/3 up the page)
        title_y = self.page_height * 0.67

        # Main title with curved text
        c.setFillColor(ACCENT_COLOR_DARK)

        # Split title into lines
        title_lines = self.title.split('\n') if '\n' in self.title else [self.title]

        # Calculate positions for text
        line_height = 52
        total_text_height = len(title_lines) * line_height
        start_y = title_y + (total_text_height / 2) - line_height

        # Decorative lines ABOVE the title only (double lines for elegance)
        line_width = 140
        line_y_top = start_y + 90  # Well above the first line of text
        c.setStrokeColor(ACCENT_COLOR)
        c.setLineWidth(2.5)
        c.line(
            (self.page_width - line_width) / 2,
            line_y_top,
            (self.page_width + line_width) / 2,
            line_y_top
        )
        c.setLineWidth(1)
        c.line(
            (self.page_width - line_width) / 2,
            line_y_top + 6,
            (self.page_width + line_width) / 2,
            line_y_top + 6
        )

        # Draw title text
        c.setFillColor(ACCENT_COLOR_DARK)
        c.setFont(TITLE_FONT, 42)
        for i, line in enumerate(title_lines):
            text_width = c.stringWidth(line, TITLE_FONT, 42)
            c.drawString(
                (self.page_width - text_width) / 2,
                start_y - (i * line_height),
                line
            )

        c.restoreState()

        # Draw photo montage if we have images - centered in middle area
        if self.cover_images:
            # Large photos in the middle of the page
            montage_height = self.page_height * 0.45
            montage_y = self.page_height * 0.08

            montage = PhotoMontageStrip(
                self.cover_images,
                self.page_width,
                montage_height,
                seed=hash(self.title),
                show_backdrop=False  # No decorative lines on cover page
            )
            c.saveState()
            c.translate(0, montage_y)
            montage.canv = c
            montage.draw()
            c.restoreState()


class CategoryDivider(Flowable):
    """A full-width category divider page with decorative background and photo montage."""

    def __init__(self, category_name, page_width, page_height, category_images: list[Path] = None):
        Flowable.__init__(self)
        self.category_name = category_name
        self.page_width = page_width
        self.page_height = page_height
        self.category_images = category_images or []
        self.width = page_width
        self.height = page_height

    def draw(self):
        c = self.canv

        # Draw subtle geometric pattern background
        c.saveState()

        # Light background
        c.setFillColor(colors.HexColor('#fdfcfb'))
        c.rect(0, 0, self.page_width, self.page_height, fill=1, stroke=0)

        # Subtle diagonal lines pattern
        c.setStrokeColor(colors.HexColor('#f0ebe6'))
        c.setLineWidth(0.5)
        spacing = 20
        for i in range(-int(self.page_height / spacing), int(self.page_width / spacing) + 1):
            x_start = i * spacing
            c.line(x_start, 0, x_start + self.page_height, self.page_height)

        # Decorative circles in corners
        c.setFillColor(colors.HexColor('#f5ebe3'))
        c.circle(0, self.page_height, 80, fill=1, stroke=0)
        c.circle(self.page_width, 0, 120, fill=1, stroke=0)

        # Calculate vertical positions based on whether we have images
        has_images = bool(self.category_images)
        
        if has_images:
            # With images: title in upper portion, large montage below
            title_y = self.page_height * 0.75
            montage_y = self.page_height * 0.02
            montage_height = self.page_height * 0.58
        else:
            # Without images: centered layout (original)
            title_y = self.page_height / 2

        # Accent line above title
        c.setStrokeColor(ACCENT_COLOR)
        c.setLineWidth(2)
        line_width = 60
        c.line(
            (self.page_width - line_width) / 2,
            title_y + 50,
            (self.page_width + line_width) / 2,
            title_y + 50
        )

        # Category name
        c.setFillColor(ACCENT_COLOR_DARK)
        c.setFont(TITLE_FONT, 36)
        text_width = c.stringWidth(self.category_name, TITLE_FONT, 36)
        c.drawString(
            (self.page_width - text_width) / 2,
            title_y,
            self.category_name
        )

        # Subtitle
        c.setFillColor(TEXT_COLOR_MUTED)
        c.setFont(BODY_FONT, 12)
        subtitle = "RECIPES"
        subtitle_width = c.stringWidth(subtitle, BODY_FONT, 12)
        c.drawString(
            (self.page_width - subtitle_width) / 2,
            title_y - 30,
            subtitle
        )

        c.restoreState()

        # Draw photo montage strip if we have images
        if has_images:
            montage = PhotoMontageStrip(
                self.category_images, 
                self.page_width,
                montage_height,
                seed=hash(self.category_name)
            )
            c.saveState()
            c.translate(0, montage_y)
            montage.canv = c
            montage.draw()
            c.restoreState()


# =============================================================================
# PDF Generator - Create formatted output PDF
# =============================================================================

def create_styles():
    """Create paragraph styles for the recipe PDF."""
    register_fonts()
    styles = getSampleStyleSheet()

    styles.add(ParagraphStyle(
        name='RecipeTitle',
        fontName=TITLE_FONT,
        fontSize=22,
        leading=26,
        spaceAfter=6,
        textColor=TEXT_COLOR,
    ))

    styles.add(ParagraphStyle(
        name='Servings',
        fontName=BODY_FONT,
        fontSize=10,
        leading=14,
        textColor=TEXT_COLOR_MUTED,
        spaceAfter=4,
    ))

    styles.add(ParagraphStyle(
        name='SectionHeader',
        fontName=BODY_FONT_BOLD,
        fontSize=11,
        leading=14,
        spaceBefore=14,
        spaceAfter=8,
        textColor=ACCENT_COLOR,
    ))

    styles.add(ParagraphStyle(
        name='SubsectionHeader',
        fontName=BODY_FONT_BOLD,
        fontSize=10,
        leading=14,
        spaceBefore=10,
        spaceAfter=4,
        textColor=ACCENT_COLOR_DARK,
    ))

    styles.add(ParagraphStyle(
        name='Ingredient',
        fontName=BODY_FONT,
        fontSize=10,
        leading=14,
        leftIndent=0,
        spaceAfter=2,
        textColor=TEXT_COLOR,
    ))

    styles.add(ParagraphStyle(
        name='Instruction',
        fontName=BODY_FONT,
        fontSize=10,
        leading=15,
        leftIndent=0,  # No extra indent - table handles positioning
        spaceAfter=6,
        textColor=TEXT_COLOR,
    ))

    styles.add(ParagraphStyle(
        name='TOCTitle',
        fontName=TITLE_FONT,
        fontSize=28,
        leading=34,
        spaceAfter=30,
        textColor=TEXT_COLOR,
        alignment=1,  # Center
    ))

    styles.add(ParagraphStyle(
        name='TOCCategory',
        fontName=BODY_FONT_BOLD,
        fontSize=12,
        leading=18,
        spaceBefore=16,
        spaceAfter=6,
        textColor=ACCENT_COLOR,
    ))

    styles.add(ParagraphStyle(
        name='TOCEntry',
        fontName=BODY_FONT,
        fontSize=10,
        leading=16,
        leftIndent=12,
        textColor=TEXT_COLOR,
    ))

    styles.add(ParagraphStyle(
        name='IndexTitle',
        fontName=TITLE_FONT,
        fontSize=24,
        leading=30,
        spaceAfter=20,
        textColor=TEXT_COLOR,
        alignment=1,
    ))

    styles.add(ParagraphStyle(
        name='IndexEntry',
        fontName=BODY_FONT,
        fontSize=9,
        leading=14,
        textColor=TEXT_COLOR,
    ))

    return styles


def build_recipe_flowables(recipe: Recipe, styles) -> list:
    """Build ReportLab flowables for a single recipe."""
    flowables = []

    # Header section with photo and title
    photo_img = None

    # Photo (if available) - 2 inch square, aligned with margins
    photo_size = 2.0 * inch
    if recipe.photo:
        try:
            img_buffer = io.BytesIO(recipe.photo)
            photo_img = Image(img_buffer, width=photo_size, height=photo_size)
            photo_img.hAlign = 'LEFT'
            photo_img.vAlign = 'TOP'
        except Exception:
            pass

    # Title and nutrition
    title_para = Paragraph(recipe.title, styles['RecipeTitle'])

    # Nutrition display (styled bar)
    nutrition_flowable = None
    if recipe.nutrition:
        nutrition_flowable = NutritionBar(recipe.nutrition, width=4.0*inch)

    # Create header layout with photo beside title
    if photo_img:
        photo_img.hAlign = 'LEFT'
        photo_img.vAlign = 'TOP'

        # Build title content
        title_content = [[title_para]]
        if nutrition_flowable:
            title_content.append([Spacer(1, 4)])
            title_content.append([nutrition_flowable])

        title_table = Table(title_content)
        title_table.setStyle(TableStyle([
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
        ]))
        title_table.spaceBefore = 0
        title_table.spaceAfter = 0

        photo_col_width = photo_size
        gap = 0.2 * inch
        title_col_width = 7 * inch - photo_size - gap

        header_table = Table(
            [[photo_img, title_table]],
            colWidths=[photo_col_width, title_col_width],
        )
        header_table.hAlign = 'LEFT'
        header_table.setStyle(TableStyle([
            ('ALIGN', (0, 0), (0, 0), 'LEFT'),
            ('VALIGN', (0, 0), (0, 0), 'TOP'),
            ('VALIGN', (1, 0), (1, 0), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 0),
            ('RIGHTPADDING', (0, 0), (-1, -1), 0),
            ('TOPPADDING', (0, 0), (-1, -1), 0),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
            ('LEFTPADDING', (1, 0), (1, 0), gap),
        ]))
        header_table.spaceBefore = 0
        header_table.spaceAfter = 0
        flowables.append(header_table)
    else:
        flowables.append(title_para)
        if nutrition_flowable:
            flowables.append(Spacer(1, 4))
            flowables.append(nutrition_flowable)

    # Add separator line after header
    flowables.append(Spacer(1, 12))
    flowables.append(HRFlowable(
        width="100%",
        thickness=1,
        color=DIVIDER_COLOR,
        spaceAfter=12,
    ))

    # Ingredients section
    if recipe.ingredients:
        flowables.append(Paragraph("INGREDIENTS", styles['SectionHeader']))

        # Collect all ingredients for potential two-column layout
        for section in recipe.ingredients:
            section_flowables = []

            if section.header:
                section_flowables.append(
                    Paragraph(section.header, styles['SubsectionHeader'])
                )

            # Count total items in this section
            total_items = len(section.items)

            if total_items >= 6:
                # Two-column layout for 6+ items
                mid = (total_items + 1) // 2
                left_items = section.items[:mid]
                right_items = section.items[mid:]

                # Build left and right columns as lists of flowables
                left_col = []
                right_col = []

                for item in left_items:
                    item_escaped = item.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
                    left_col.append(Paragraph(f"• {item_escaped}", styles['Ingredient']))

                for item in right_items:
                    item_escaped = item.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
                    right_col.append(Paragraph(f"• {item_escaped}", styles['Ingredient']))

                # Create two-column table with single row containing all items per column
                col_width = 3.4 * inch
                col_table = Table([[left_col, right_col]], colWidths=[col_width, col_width])
                col_table.setStyle(TableStyle([
                    ('LEFTPADDING', (0, 0), (-1, -1), 0),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 8),
                    ('TOPPADDING', (0, 0), (-1, -1), 0),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 0),
                    ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ]))
                section_flowables.append(col_table)
            else:
                # Single column for fewer items
                for item in section.items:
                    item_escaped = item.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
                    section_flowables.append(
                        Paragraph(f"• {item_escaped}", styles['Ingredient'])
                    )

            flowables.append(KeepTogether(section_flowables))

    flowables.append(Spacer(1, 8))

    # Instructions section with styled step numbers
    if recipe.instructions:
        flowables.append(Paragraph("INSTRUCTIONS", styles['SectionHeader']))

        step_num = 1
        for section in recipe.instructions:
            if section.header:
                flowables.append(
                    Paragraph(section.header, styles['SubsectionHeader'])
                )
            for step in section.steps:
                # Create step with styled number badge
                step_escaped = step.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

                # Create table with step number badge and text
                # Inset to align with ingredients, tight gap between number and text
                step_badge = StepNumber(step_num, size=16)
                step_text = Paragraph(step_escaped, styles['Instruction'])

                step_table = Table(
                    [[step_badge, step_text]],
                    colWidths=[22, 6.7 * inch],  # Tighter number column
                )
                step_table.setStyle(TableStyle([
                    ('LEFTPADDING', (0, 0), (0, 0), 0),  # No extra padding on number
                    ('LEFTPADDING', (1, 0), (1, 0), 4),  # Small gap to text
                    ('RIGHTPADDING', (0, 0), (-1, -1), 0),
                    ('TOPPADDING', (0, 0), (-1, -1), 0),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
                    ('VALIGN', (0, 0), (0, 0), 'TOP'),
                    ('VALIGN', (1, 0), (1, 0), 'TOP'),
                ]))
                flowables.append(step_table)
                step_num += 1

    return flowables


def build_toc_flowables(recipes: list[Recipe], styles, content_width: float) -> list:
    """Build Table of Contents flowables (alphabetical list without page numbers)."""
    flowables = []

    flowables.append(Spacer(1, 0.5 * inch))
    flowables.append(Paragraph("Table of Contents", styles['TOCTitle']))
    flowables.append(Spacer(1, 0.3 * inch))

    # Sort recipes alphabetically
    sorted_recipes = sorted(recipes, key=lambda r: r.title.lower())

    # Group by first letter
    current_letter = None

    for recipe in sorted_recipes:
        first_letter = recipe.title[0].upper() if recipe.title else "?"

        if first_letter != current_letter:
            if current_letter is not None:
                flowables.append(Spacer(1, 6))
            current_letter = first_letter

            # Letter header
            letter_style = ParagraphStyle(
                'LetterHeader',
                parent=styles['TOCEntry'],
                fontName=BODY_FONT_BOLD,
                fontSize=11,
                textColor=ACCENT_COLOR,
                spaceBefore=8,
                spaceAfter=4,
            )
            flowables.append(Paragraph(current_letter, letter_style))

        flowables.append(Paragraph(recipe.title, styles['TOCEntry']))

    return flowables


def generate_pdf(recipes: list[Recipe], output_path: Path, category_images: dict[str, list[Path]] = None, cover_images: list[Path] = None):
    """Generate a consolidated PDF from all recipes with dividers."""
    register_fonts()
    styles = create_styles()
    category_images = category_images or {}
    cover_images = cover_images or []

    # Calculate content dimensions
    page_width, page_height = letter
    margin = 0.75 * inch
    content_width = page_width - 2 * margin
    content_height = page_height - 2 * margin

    # Build all flowables
    all_flowables = []

    # Cover Page (if images available)
    if cover_images:
        all_flowables.append(CoverPage("Anderico Family\nRecipe Book", content_width, content_height, cover_images))
        all_flowables.append(PageBreak())

    # Table of Contents (without page numbers)
    toc_flowables = build_toc_flowables(recipes, styles, content_width)
    all_flowables.extend(toc_flowables)
    all_flowables.append(PageBreak())

    # Category dividers with recipes sorted alphabetically
    for category in CATEGORIES:
        # Get images for this category divider
        cat_images = category_images.get(category, [])
        if not cat_images:
            continue  # Skip categories without images

        # Category divider with photo montage
        all_flowables.append(CategoryDivider(category, content_width, content_height - 0.5*inch, cat_images))
        all_flowables.append(PageBreak())

    # All recipes sorted alphabetically
    sorted_recipes = sorted(recipes, key=lambda r: r.title.lower())
    for i, recipe in enumerate(sorted_recipes):
        if i > 0:
            all_flowables.append(PageBreak())
        all_flowables.extend(build_recipe_flowables(recipe, styles))

    # Create document (no page numbering)
    doc = BaseDocTemplate(
        str(output_path),
        pagesize=letter,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=margin,
        bottomMargin=margin,
    )

    # Create frame and page template (no footer callback)
    frame = Frame(
        doc.leftMargin,
        doc.bottomMargin,
        doc.width,
        doc.height,
        id='normal',
        leftPadding=0,
        rightPadding=0,
        topPadding=0,
        bottomPadding=0,
    )

    template = PageTemplate(id='recipe', frames=frame)
    doc.addPageTemplates([template])

    # Build the PDF
    doc.build(all_flowables)


# =============================================================================
# Batch Processing
# =============================================================================

def process_folder(input_folder: Path, output_path: Path):
    """Process all PDFs in a folder and generate consolidated output."""
    # Find all PDF files
    pdf_files = sorted(input_folder.glob("*.pdf"))

    if not pdf_files:
        print(f"No PDF files found in {input_folder}")
        return

    print(f"Found {len(pdf_files)} PDF files")

    # Parse all recipes
    recipes = []
    for pdf_file in pdf_files:
        print(f"  Parsing: {pdf_file.name}")
        try:
            recipe = parse_recime_pdf(pdf_file)
            # Store filename for AI context
            recipe._source_filename = pdf_file.stem
            recipes.append(recipe)
        except Exception as e:
            print(f"    Error parsing {pdf_file.name}: {e}")

    if not recipes:
        print("No recipes were successfully parsed")
        return

    # Use AI to clean up titles, ingredients, and instructions
    if HAS_OPENAI and os.environ.get("OPENAI_API_KEY"):
        batch_cleanup_recipes_with_ai(recipes, input_folder)
    else:
        print("\nNote: Set OPENAI_API_KEY for AI-powered title cleanup")

    # Sort recipes alphabetically by title
    recipes.sort(key=lambda r: r.title.lower())

    # Estimate nutrition for all recipes
    if HAS_OPENAI and os.environ.get("OPENAI_API_KEY"):
        nutrition_cache = load_nutrition_cache(input_folder)
        cache_updated = False

        if recipes:
            print(f"\nEstimating nutrition for {len(recipes)} recipes...")

        for recipe in recipes:
            # Check cache first
            cache_key = recipe.title.lower().strip()
            if cache_key in nutrition_cache:
                cached = nutrition_cache[cache_key]
                recipe.nutrition = NutritionInfo(
                    calories=cached.get("calories", 0),
                    protein=cached.get("protein", 0),
                    carbs=cached.get("carbs", 0),
                    fat=cached.get("fat", 0),
                    fiber=cached.get("fiber", 0),
                )
                print(f"  {recipe.title}: using cached nutrition data")
            else:
                print(f"  {recipe.title}: estimating nutrition via OpenAI...")
                nutrition = estimate_nutrition(recipe.title, recipe.ingredients, recipe.servings)
                if nutrition:
                    recipe.nutrition = nutrition
                    # Cache the result
                    nutrition_cache[cache_key] = {
                        "calories": nutrition.calories,
                        "protein": nutrition.protein,
                        "carbs": nutrition.carbs,
                        "fat": nutrition.fat,
                        "fiber": nutrition.fiber,
                    }
                    cache_updated = True

        if cache_updated:
            save_nutrition_cache(input_folder, nutrition_cache)
    else:
        if not HAS_OPENAI:
            print("\nNote: Install 'openai' package to enable nutrition estimation (pip install openai)")
        elif not os.environ.get("OPENAI_API_KEY"):
            print("\nNote: Set OPENAI_API_KEY environment variable to enable nutrition estimation")

    # Generate images for recipes without photos using DALL-E
    if HAS_OPENAI and os.environ.get("OPENAI_API_KEY"):
        recipes_without_photos = [r for r in recipes if not r.photo]
        if recipes_without_photos:
            print(f"\nGenerating images for {len(recipes_without_photos)} recipes without photos...")
            for recipe in recipes_without_photos:
                print(f"  {recipe.title}:")
                generated_image = generate_recipe_image(recipe.title, recipe.ingredients, input_folder)
                if generated_image:
                    recipe.photo = generated_image
                    recipe.photo_ext = "png"

    # Load category images from Recipe Book folder
    recipe_book_path = input_folder.parent / "Recipe Book"
    category_images = load_category_images(recipe_book_path)
    if category_images:
        total_images = sum(len(imgs) for imgs in category_images.values())
        print(f"\nLoaded {total_images} images from {len(category_images)} category folders")

    # Load cover images from Recipe Book/Cover Page folder
    cover_images = load_cover_images(recipe_book_path)
    if cover_images:
        print(f"Loaded {len(cover_images)} cover images")

    # Generate output PDF
    print(f"\nGenerating output PDF with {len(recipes)} recipes...")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    generate_pdf(recipes, output_path, category_images, cover_images)
    print(f"Output saved to: {output_path}")


# =============================================================================
# CLI
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Convert ReciMe PDF exports into formatted, printable recipe pages."
    )
    parser.add_argument(
        "--input", "-i",
        type=Path,
        default=Path("./input"),
        help="Input folder containing ReciMe PDF files (default: ./input)",
    )
    parser.add_argument(
        "--output", "-o",
        type=Path,
        default=Path("./output/recipes.pdf"),
        help="Output PDF file path (default: ./output/recipes.pdf)",
    )

    args = parser.parse_args()

    if not args.input.exists():
        print(f"Input folder does not exist: {args.input}")
        print("Creating input folder...")
        args.input.mkdir(parents=True, exist_ok=True)
        print(f"Please place your ReciMe PDF files in: {args.input}")
        return

    process_folder(args.input, args.output)


if __name__ == "__main__":
    main()
