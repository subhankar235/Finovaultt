import React from 'react';

const AiAvatar = ({ 
  status = 'idle', 
  size = 'md' 
}) => {
  const sizeClasses = {
    sm: 'w-12 h-12',
    md: 'w-24 h-24',
    lg: 'w-32 h-32'
  };

  return (
    <div className={`ai-avatar-container ${sizeClasses[size]}`}>
      <div className={`ai-avatar-wrap ${status === 'active' ? 'ai-avatar-glow' : ''} ${status === 'active' ? 'animate-float' : ''}`}>
        <svg viewBox="0 0 1000 1000" className="w-full h-full" aria-label="Friendly robot assistant" role="img">
          <defs>
            <linearGradient id="spaceBg" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#000000" />
              <stop offset="46%" stop-color="#000205" />
              <stop offset="72%" stop-color="#02192d" />
              <stop offset="100%" stop-color="#08647a" />
            </linearGradient>
            <radialGradient id="headGrad" cx="48%" cy="22%" r="72%">
              <stop offset="0%" stop-color="#ffffff" />
              <stop offset="68%" stop-color="#f2f4f7" />
              <stop offset="92%" stop-color="#cfd5dd" />
              <stop offset="100%" stop-color="#aeb6c0" />
            </radialGradient>
            <linearGradient id="visorBg" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#7c848c" />
              <stop offset="52%" stop-color="#656d75" />
              <stop offset="54%" stop-color="#535b63" />
              <stop offset="100%" stop-color="#454c53" />
            </linearGradient>
            <linearGradient id="visorRim" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stop-color="#0b1d2b" />
              <stop offset="55%" stop-color="#172736" />
              <stop offset="100%" stop-color="#d7e4ec" />
            </linearGradient>
            <radialGradient id="eyeOuter" cx="38%" cy="32%" r="65%">
              <stop offset="0%" stop-color="#33d4ff" />
              <stop offset="65%" stop-color="#0095cf" />
              <stop offset="100%" stop-color="#00618c" />
            </radialGradient>
            <radialGradient id="eyePupil" cx="35%" cy="30%" r="68%">
              <stop offset="0%" stop-color="#007ab0" />
              <stop offset="65%" stop-color="#004d73" />
              <stop offset="100%" stop-color="#002e47" />
            </radialGradient>
            <linearGradient id="armGrad" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stop-color="#ffffff" />
              <stop offset="65%" stop-color="#e3e7ec" />
              <stop offset="100%" stop-color="#b4bcc6" />
            </linearGradient>
            <linearGradient id="cyanStripe" x1="0" y1="0" x2="1" y2="0">
              <stop offset="0%" stop-color="#006b94" />
              <stop offset="50%" stop-color="#0099c9" />
              <stop offset="100%" stop-color="#006b94" />
            </linearGradient>
            <clipPath id="headClip">
              <path d="M 530 192 C 725 192 840 315 840 468 C 840 582 762 666 655 702 C 595 722 465 722 405 702 C 298 666 220 582 220 468 C 220 315 335 192 530 192 Z" />
            </clipPath>
          </defs>

          <rect width="1000" height="1000" fill="url(#spaceBg)" />

          <g id="stars">
            <path d="M 96 146 Q 96 177 67 177 Q 96 177 96 208 Q 96 177 125 177 Q 96 177 96 146 Z" fill="#e9f2f7" />
            <path d="M 480 48 Q 480 74 456 74 Q 480 74 480 100 Q 480 74 504 74 Q 480 74 480 48 Z" fill="#dce6ed" />
            <path d="M 901 72 Q 901 114 862 114 Q 901 114 901 156 Q 901 114 940 114 Q 901 114 901 72 Z" fill="#f3f7fa" />
            <circle cx="114" cy="115" r="3.2" fill="#29b6e6" />
            <circle cx="163" cy="136" r="3.5" fill="#279fd1" />
            <circle cx="149" cy="197" r="2.8" fill="#c7d156" />
            <circle cx="195" cy="95" r="2.5" fill="#d97a7a" />
            <circle cx="811" cy="79" r="3.6" fill="#a2cc47" />
            <circle cx="817" cy="191" r="5.5" fill="#18a8d8" />
            <circle cx="894" cy="214" r="4.8" fill="#0d97c7" />
            <circle cx="728" cy="252" r="3.8" fill="#e08989" />
          </g>

          <g id="left-limb">
            <path d="M 364 652 L 315 654 L 324 675 L 368 674 Z" fill="#27323c" />
            <path d="M 368 655 C 336 676 314 714 302 752 C 306 761 322 762 338 754 C 366 739 390 718 398 698 Z" fill="url(#armGrad)" stroke="#8e98a3" stroke-width="2" />
            <path d="M 374 662 C 350 682 332 710 320 752 C 306 761 322 762 338 754 C 366 739 390 718 398 698 Z" fill="none" stroke="#ffffff" stroke-width="7" stroke-linecap="round" opacity="0.7" />
            <ellipse cx="313" cy="757" rx="6" ry="8" fill="#e3e7ec" stroke="#8e98a3" stroke-width="1.5" />
            <ellipse cx="326" cy="758" rx="5.5" ry="7.5" fill="#d7dde4" stroke="#8e98a3" stroke-width="1.5" />
          </g>

          <g id="right-limb">
            <path d="M 696 652 L 745 654 L 736 675 L 692 674 Z" fill="#27323c" />
            <path d="M 692 655 C 724 676 746 714 758 752 C 754 761 738 762 722 754 C 694 739 670 718 662 698 Z" fill="url(#armGrad)" stroke="#8e98a3" stroke-width="2" />
            <path d="M 686 662 C 710 682 728 710 740 744" fill="none" stroke="#ffffff" stroke-width="7" stroke-linecap="round" opacity="0.7" />
            <ellipse cx="747" cy="757" rx="6" ry="8" fill="#e3e7ec" stroke="#8e98a3" stroke-width="1.5" />
            <ellipse cx="734" cy="758" rx="5.5" ry="7.5" fill="#d7dde4" stroke="#8e98a3" stroke-width="1.5" />
          </g>

          <g id="head" clip-path="url(#headClip)">
            <rect x="200" y="180" width="660" height="560" fill="url(#headGrad)" />
            <ellipse cx="530" cy="245" rx="165" ry="42" fill="#ffffff" opacity="0.92" />
            <path d="M 275 268 Q 530 412 785 268" fill="none" stroke="#9ea6b0" stroke-width="4" />
            <path d="M 275 273 Q 530 417 785 273" fill="none" stroke="#ffffff" stroke-width="2.5" opacity="0.7" />
            <path d="M 282 465 C 282 372 342 332 530 332 C 718 332 778 372 778 465 C 778 522 764 548 725 554 C 630 568 430 568 335 554 C 296 548 282 522 282 465 Z" fill="url(#visorRim)" stroke="#6d7680" stroke-width="5" />
            <path d="M 299 465 C 299 384 352 347 530 347 C 708 347 761 384 761 465 C 761 512 749 533 715 538 C 625 551 435 551 345 538 C 311 533 299 512 299 465 Z" fill="url(#visorBg)" />
            <path d="M 304 468 Q 530 434 756 468 L 756 525 Q 530 555 304 525 Z" fill="#2c333a" opacity="0.28" />

            <g id="left-eye">
              <circle r="63" fill="#ffffff" />
              <circle r="53" fill="url(#eyeOuter)" />
              <circle cx="8" cy="4" r="34" fill="url(#eyePupil)" />
              <circle cx="-20" cy="-18" r="14" fill="#9beeff" opacity="0.85" />
              <circle cx="24" cy="22" r="5" fill="#ffffff" opacity="0.45" />
            </g>

            <g id="right-eye">
              <circle r="63" fill="#ffffff" />
              <circle r="53" fill="url(#eyeOuter)" />
              <circle cx="8" cy="4" r="34" fill="url(#eyePupil)" />
              <circle cx="-20" cy="-18" r="14" fill="#9beeff" opacity="0.85" />
              <circle cx="24" cy="22" r="5" fill="#ffffff" opacity="0.45" />
            </g>

            <path d="M 498 623 Q 554 628 576 588" fill="none" stroke="#0075a1" stroke-width="11" stroke-linecap="round" />
          </g>

          <g id="left-ear">
            <ellipse rx="32" ry="60" fill="#ffffff" stroke="#8a949f" stroke-width="3" />
            <ellipse rx="25" ry="52" fill="none" stroke="#22b6e6" stroke-width="4" stroke-dasharray="14 6" />
            <ellipse rx="16" ry="34" fill="#dce3ea" stroke="#53606c" stroke-width="3" />
            <ellipse cx="4" ry="18" rx="9" ry="20" fill="#1887b3" />
          </g>

          <g id="right-ear">
            <ellipse rx="32" ry="60" fill="#ffffff" stroke="#8a949f" stroke-width="3" />
            <ellipse rx="25" ry="52" fill="none" stroke="#22b6e6" stroke-width="4" stroke-dasharray="14 6" />
            <ellipse rx="16" ry="34" fill="#dce3ea" stroke="#53606c" stroke-width="3" />
            <ellipse cx="-4" ry="18" rx="9" ry="20" fill="#1887b3" />
          </g>
        </svg>
      </div>
    </div>
  );
};

export default AiAvatar;
