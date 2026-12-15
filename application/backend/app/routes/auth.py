"""
auth.py
-------
API routes for user login and registration. Validates SFSU emails,
hashes passwords with bcrypt, and handles session management.

Contributors: Ranjiv Jithendran, Dhvanil Bhagat
"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from typing import Optional, Dict, Any, Literal
from datetime import datetime
import re
from urllib.parse import urlsplit

from app.db.database import get_db
from app.db.models import User
from app.services.auth import hash_password, verify_password
from app.services.tokens import create_access_token
from app.dependencies import get_current_user, get_optional_current_user
from app.services.ratelimit import RateLimiter

# Throttle credential endpoints to blunt brute-force / enumeration. Keyed by
# client IP + path; see app/services/ratelimit.py for limitations.
login_limiter = RateLimiter(max_requests=10, window_seconds=60)
register_limiter = RateLimiter(max_requests=5, window_seconds=60)


def _require_self_or_admin(current_user: User, user_id: int) -> None:
    """Authorize that the caller is acting on their own resource (or is admin)."""
    if current_user.id != user_id and not getattr(current_user, "is_admin", False):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not allowed to modify this user's data",
        )


router = APIRouter(prefix="/api/auth", tags=["authentication"])

# Pre-computed hash used to keep login response timing constant when an email
# does not exist, preventing user-enumeration via timing analysis.
_DUMMY_PASSWORD_HASH = hash_password("invalid-password-placeholder")
_DATA_IMAGE_URL = re.compile(
    r"data:image/(?:png|jpeg|jpg|webp|gif);base64,[A-Za-z0-9+/]+={0,2}"
)


# Request/Response models
class UserRegistration(BaseModel):
    """User registration request model."""
    email: EmailStr
    password: str
    first_name: str = Field(..., min_length=1, max_length=50)
    last_name: str = Field(..., min_length=1, max_length=50)
    major: Optional[str] = Field(None, max_length=100)

    @field_validator('email', mode='before')
    @classmethod
    def normalize_email(cls, v):
        if isinstance(v, str):
            return v.strip().lower()
        return v
    
    @field_validator('password')
    @classmethod
    def validate_password(cls, v):
        if len(v) < 8:
            raise ValueError('Password must be at least 8 characters long')
        # bcrypt only considers the first 72 bytes; reject longer inputs so a
        # password is never silently truncated (a real correctness/security bug).
        if len(v.encode('utf-8')) > 72:
            raise ValueError('Password must be at most 72 bytes long')
        return v
    
    @field_validator('email')
    @classmethod
    def validate_sfsu_email(cls, v):
        if not str(v).endswith('@sfsu.edu'):
            raise ValueError('Email must be a valid SFSU email (@sfsu.edu)')
        return v

    @field_validator('first_name', 'last_name')
    @classmethod
    def validate_name(cls, v):
        value = v.strip()
        if not value:
            raise ValueError('Name must not be empty')
        return value


class UserLogin(BaseModel):
    """User login request model."""
    email: EmailStr
    password: str

    @field_validator('email', mode='before')
    @classmethod
    def normalize_email(cls, v):
        if isinstance(v, str):
            return v.strip().lower()
        return v


class UserResponse(BaseModel):
    """User response model (without sensitive data)."""
    id: int
    email: Optional[str]
    first_name: str
    last_name: str
    major: Optional[str] = None
    account_status: str
    profile_photo_url: Optional[str] = None
    is_admin: bool = False

    model_config = ConfigDict(from_attributes=True)


class ProfilePhotoUpdate(BaseModel):
    """Request model for updating profile photo URL."""
    profile_photo_url: str
    
    @field_validator('profile_photo_url')
    @classmethod
    def validate_photo_size(cls, v):
        """Allow bounded image data URLs, HTTPS URLs, or an empty value."""
        if not v:
            return v

        value_size = len(v)
        estimated_image_size_mb = value_size / (1024 * 1024) / 1.33
        if value_size > 6_666_666:
            raise ValueError(
                f'Profile photo is too large ({estimated_image_size_mb:.2f}MB). '
                'Maximum size is 3.75MB. Please compress the image, resize it '
                'to a smaller resolution, or use a smaller file.'
            )

        if _DATA_IMAGE_URL.fullmatch(v):
            return v

        parsed = urlsplit(v)
        if parsed.scheme == 'https' and parsed.netloc:
            return v

        raise ValueError(
            'Profile photo must be empty, an HTTPS URL, or a supported base64 '
            'image data URL'
        )


@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(register_limiter)],
)
def register_user(
    user_data: UserRegistration,
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """
    Register a new user account.
    
    **Request Body:**
    - **email**: SFSU email address (must end with @sfsu.edu)
    - **password**: Password (minimum 8 characters)
    - **first_name**: User's first name
    - **last_name**: User's last name
    - **major**: Optional major field
    
    **Returns:**
    - User object (without password hash)
    - Success message
    
    **Example Request:**
    ```json
    {
        "email": "student@sfsu.edu",
        "password": "securepass123",
        "first_name": "John",
        "last_name": "Doe",
        "major": "Computer Science"
    }
    ```
    """
    # Normalize email to lowercase for consistency
    normalized_email = str(user_data.email).strip().lower()

    # Pre-check for a friendly error, but rely on the DB UNIQUE(email) index as
    # the source of truth: two concurrent registrations can both pass this check,
    # so we also catch IntegrityError on commit (no unhandled 500 race).
    existing_user = db.query(User).filter(User.email == normalized_email).first()
    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )

    # Hash password
    password_hash = hash_password(user_data.password)

    # Create new user with normalized email
    new_user = User(
        email=normalized_email,
        password_hash=password_hash,
        first_name=user_data.first_name,
        last_name=user_data.last_name,
        major=user_data.major,
        account_status='active'
    )

    db.add(new_user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )
    db.refresh(new_user)

    return {
        "message": "User registered successfully",
        "user": UserResponse.model_validate(new_user).model_dump(),
        "access_token": create_access_token(new_user.id),
        "token_type": "bearer",
    }


@router.post("/login", dependencies=[Depends(login_limiter)])
def login_user(
    login_data: UserLogin,
    db: Session = Depends(get_db)
) -> Dict[str, Any]:
    """
    Authenticate a user and return user information.
    
    **Request Body:**
    - **email**: User's email address
    - **password**: User's password
    
    **Returns:**
    - User object (without password hash)
    - Success message
    
    **Example Request:**
    ```json
    {
        "email": "student@sfsu.edu",
        "password": "securepass123"
    }
    ```
    """
    # Normalize email to lowercase for consistency
    normalized_email = str(login_data.email).strip().lower()
    
    # Find user by email (case-insensitive)
    user = db.query(User).filter(User.email == normalized_email).first()

    if not user:
        # Run a dummy verification so the response takes a comparable amount of
        # time whether or not the account exists (mitigates user enumeration).
        verify_password(login_data.password, _DUMMY_PASSWORD_HASH)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )
    
    # Verify password
    if not user.password_hash or not verify_password(login_data.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password"
        )
    
    # Check account status
    if user.account_status != 'active':
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Account is {user.account_status}"
        )
    
    # Update last login
    user.last_login = datetime.utcnow()
    db.commit()

    return {
        "message": "Login successful",
        "user": UserResponse.model_validate(user).model_dump(),
        "access_token": create_access_token(user.id),
        "token_type": "bearer",
    }


@router.patch("/users/{user_id}/profile-photo")
def update_profile_photo(
    user_id: int,
    photo_data: ProfilePhotoUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Update a user's profile photo URL.
    
    **Path Parameters:**
    - **user_id**: ID of the user
    
    **Request Body:**
    - **profile_photo_url**: URL or base64 data URL of the profile photo
    
    **Returns:**
    - Updated user object
    - Success message
    
    **Example Request:**
    ```json
    {
        "profile_photo_url": "data:image/jpeg;base64,/9j/4AAQSkZJRg..."
    }
    ```
    """
    _require_self_or_admin(current_user, user_id)

    user = db.query(User).filter(User.id == user_id).first()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )

    # Calculate image size for better error messages
    photo_size_bytes = len(photo_data.profile_photo_url)
    photo_size_mb = photo_size_bytes / (1024 * 1024)
    estimated_image_mb = photo_size_mb / 1.33  # Base64 is ~33% larger
    
    # Pre-check: If image is larger than 500KB base64 (~375KB actual), warn user
    # This helps catch issues before hitting database VARCHAR(512) limits
    if photo_size_bytes > 500 * 1024:  # 500KB in base64
        # Check if it's still within our reasonable limit (3.75MB)
        if photo_size_bytes <= 6_666_666:  # Within validation limit
            # Image is valid but large - this should work if column is TEXT
            pass
        else:
            # Already caught by validator, but just in case
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Profile photo is too large ({estimated_image_mb:.2f}MB). "
                    f"Maximum size is 3.75MB. Please compress or resize the image."
                )
            )
    
    # Validate and update profile photo URL
    try:
        user.profile_photo_url = photo_data.profile_photo_url
        db.commit()
        db.refresh(user)
    except Exception as e:
        db.rollback()
        # Check if it's a database data too long error
        error_str = str(e).lower()
        if 'data too long' in error_str or '1406' in str(e):
            # Provide user-friendly error message with actionable advice
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Profile photo is too large ({estimated_image_mb:.2f}MB). "
                    f"The image needs to be smaller. "
                    f"Please try:\n"
                    f"• Compress the image using an online tool or image editor\n"
                    f"• Resize to maximum 800x800 pixels\n"
                    f"• Use JPEG format instead of PNG\n"
                    f"• Reduce image quality to 80-85%\n"
                    f"• Maximum recommended size: 2MB"
                )
            )
        # Re-raise other exceptions
        raise
    
    return {
        "message": "Profile photo updated successfully",
        "user": UserResponse.model_validate(user).model_dump()
    }


class UserProfileUpdate(BaseModel):
    """Request model for updating user profile."""
    major: Optional[str] = Field(None, max_length=100)


class TutorProfileUpdate(BaseModel):
    """Request model for updating tutor profile."""
    bio: Optional[str] = Field(None, max_length=5000)
    years_of_experience: Optional[int] = None
    tutoring_format: Optional[Literal['in_person', 'online', 'hybrid']] = None
    preferred_meeting_location: Optional[str] = Field(None, max_length=255)


@router.get("/users/{user_id}/profile")
def get_user_profile(
    user_id: int,
    db: Session = Depends(get_db),
    current_user: Optional[User] = Depends(get_optional_current_user),
) -> Dict[str, Any]:
    """
    Get user profile information including User and TutorProfile data.
    
    **Path Parameters:**
    - **user_id**: ID of the user
    
    **Returns:**
    - User information (major, profile_photo_url, etc.)
    - TutorProfile information (bio, experience, etc.) if exists
    """
    user = db.query(User).filter(User.id == user_id).first()
    
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )
    
    # Get user data
    user_data = UserResponse.model_validate(user).model_dump()
    may_view_email = current_user is not None and (
        current_user.id == user.id or getattr(current_user, "is_admin", False)
    )
    if not may_view_email:
        user_data["email"] = None
    
    # Get tutor profile if it exists
    from app.db.models import TutorProfile
    tutor_profile = db.query(TutorProfile).filter(TutorProfile.user_id == user_id).first()
    
    tutor_data = None
    if tutor_profile:
        tutor_data = {
            "bio": tutor_profile.bio,
            "years_of_experience": tutor_profile.years_of_experience,
            "tutoring_format": tutor_profile.tutoring_format,
            "preferred_meeting_location": tutor_profile.preferred_meeting_location,
            "verification_status": tutor_profile.verification_status,
        }
    
    return {
        "user": user_data,
        "tutor_profile": tutor_data
    }


@router.patch("/users/{user_id}/profile")
def update_user_profile(
    user_id: int,
    profile_data: UserProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Update user profile information (major, etc.).
    
    **Path Parameters:**
    - **user_id**: ID of the user
    
    **Request Body:**
    - **major**: Optional major field
    
    **Returns:**
    - Updated user object
    """
    _require_self_or_admin(current_user, user_id)

    user = db.query(User).filter(User.id == user_id).first()

    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )

    # Update user fields
    if profile_data.major is not None:
        user.major = profile_data.major
    
    db.commit()
    db.refresh(user)
    
    return {
        "message": "User profile updated successfully",
        "user": UserResponse.model_validate(user).model_dump()
    }


@router.patch("/users/{user_id}/tutor-profile")
def update_tutor_profile(
    user_id: int,
    tutor_data: TutorProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Dict[str, Any]:
    """
    Update or create tutor profile information.
    
    **Path Parameters:**
    - **user_id**: ID of the user
    
    **Request Body:**
    - **bio**: Optional bio text
    - **years_of_experience**: Optional years of experience
    - **tutoring_format**: Optional format ('in_person', 'online', 'hybrid')
    - **preferred_meeting_location**: Optional meeting location
    
    **Returns:**
    - Updated tutor profile object
    """
    from app.db.models import TutorProfile

    _require_self_or_admin(current_user, user_id)

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )

    # Get or create tutor profile
    tutor_profile = db.query(TutorProfile).filter(TutorProfile.user_id == user_id).first()
    
    if not tutor_profile:
        # Create new tutor profile
        tutor_profile = TutorProfile(
            user_id=user_id,
            bio=tutor_data.bio,
            years_of_experience=tutor_data.years_of_experience,
            tutoring_format=tutor_data.tutoring_format or 'hybrid',
            preferred_meeting_location=tutor_data.preferred_meeting_location,
            verification_status='pending'
        )
        db.add(tutor_profile)
    else:
        # Update existing tutor profile
        if tutor_data.bio is not None:
            tutor_profile.bio = tutor_data.bio
        if tutor_data.years_of_experience is not None:
            tutor_profile.years_of_experience = tutor_data.years_of_experience
        if tutor_data.tutoring_format is not None:
            tutor_profile.tutoring_format = tutor_data.tutoring_format
        if tutor_data.preferred_meeting_location is not None:
            tutor_profile.preferred_meeting_location = tutor_data.preferred_meeting_location
    
    db.commit()
    db.refresh(tutor_profile)
    
    return {
        "message": "Tutor profile updated successfully",
        "tutor_profile": {
            "bio": tutor_profile.bio,
            "years_of_experience": tutor_profile.years_of_experience,
            "tutoring_format": tutor_profile.tutoring_format,
            "preferred_meeting_location": tutor_profile.preferred_meeting_location,
            "verification_status": tutor_profile.verification_status,
        }
    }

