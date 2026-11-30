# 리서치 노트 — 무엇을 배웠고 무엇을 채택했나

작성: 2026-11-30

## 1. 사용자가 준 레퍼런스 영상 5개

| # | 제목 | 채널 |
|---|---|---|
| 1 | [클로드로 영상 편집 완전 자동화하면 생기는 일 (설치 가이드 + 스킬 공유)](https://www.youtube.com/watch?v=uTcTrFGiJ_g) | 스마트대디_SmartDaddy |
| 2 | ["100% 영상 제작 자동화" 클로드코드로 영상 편집 이대로만 따라하세요 (2편)](https://www.youtube.com/watch?v=X1jGARiC7RY) | 신영선의 AI탐구 |
| 3 | ["왕초보는 그대로 따라하세요" 클로드로 영상 편집 자동화 하는 방법](https://www.youtube.com/watch?v=NOe0m1TTA5w) | 신영선의 AI탐구 |
| 4 | [처음이라도 괜찮습니다. 클로드가 영상편집 다 해주니까 (올인원 프롬프트 나눔)](https://www.youtube.com/watch?v=kYVEPDqGxnU) | 노마드윤 |
| 5 | [클로드 영상편집, 아무것도 몰라도 되니까 클릭하세요.](https://www.youtube.com/watch?v=hKF8dBOqDWc) | 달비의 작업실 |

**한계를 먼저 밝힙니다.** YouTube가 이 클라우드 서버 IP를 봇으로 판단해 영상 본편과 자막 다운로드를 차단했습니다("Sign in to confirm you're not a bot"). 그래서 제목과 채널(oEmbed)만 확인했습니다. 내용은 이 영상들이 공통으로 다루는 공개 도구와, 같은 주제를 다룬 한국어 후기 글로 파악했습니다. 영상의 세부 설명(특정 프롬프트 문구 등)은 반영하지 못했습니다. 필요하면 영상 파일을 Drive로 주시면 다시 분석합니다.

5개 모두 **"Claude Code + 스킬로 편집 자동화"** 튜토리얼입니다. 이 생태계에서 확인한 공통 구성:

- **ffmpeg**: 실제 자르기, 붙이기, 인코딩
- **Whisper / ElevenLabs Scribe**: 음성 → 단어 단위 타임스탬프 → 말 중심 컷편집, 자막
- **video-use** (browser-use): 대화형 편집 스킬. 토킹헤드와 튜토리얼에 강함
- **Remotion / HyperFrames**: 모션그래픽, 타이틀, 키네틱 타이포
- 공통 흐름: 설치 → 레퍼런스 스타일 분석 → 촬영본 편집 → 결과 확인. 그리고 "스킬을 그대로 쓰기보다 자기 작업에 맞게 커스터마이징하라"

## 2. 오픈소스 스킬 분석

### browser-use/video-use

github.com/browser-use/video-use 를 직접 클론해서 읽었습니다. 그대로 채택한 **프로덕션 규칙**:

1. 자막과 오버레이는 필터 체인의 **맨 마지막**에 번인
2. **세그먼트별 추출 → 무손실 concat**. 이중 재인코딩을 막습니다
3. 컷 경계마다 **30 ms 오디오 페이드** (팝 방지)
4. 렌더 후 **자체 검수**: 길이, 라우드니스, 경계 프레임 확인. 보여주기 전에 스스로 검증합니다
5. 결정은 EDL(JSON)에, 세션 기록은 project.md에 남겨 다음 세션이 이어받습니다
6. "점수 함수보다 LLM의 판단이 낫다" → 기계는 후보만 추리고 최종 판단은 Claude가 컨택트시트를 보고 내립니다

**스케치영상에 맞게 바꾼 점**: video-use는 **오디오(말) 우선**입니다. 스케치영상은 대사가 거의 없는 B롤과 음악이 중심입니다. 그래서:

- 컷 후보 기준을 발화 경계에서 **화면 품질과 관심도 + 음악 박자 그리드**로 바꿨습니다
- 현장음은 이벤트(박수·환호) 감지와 레벨 조절에만 씁니다
- 대신 "편집 전략을 먼저 확인받는다"는 규칙은 사용자 요청("우선 초안을 만들고 피드백으로 수정")에 맞춰 **초안 먼저 → 피드백 루프**로 바꿨습니다

### HyperFrames (heygen-com/hyperframes), Remotion skills

- 모션그래픽과 타이틀을 HTML/React로 만드는 엔진입니다. 현재 파이프라인의 타이틀과 엔딩카드는 ASS 자막 엔진으로 만듭니다(가볍고 빠름).
- 브랜드 모션(로고 애니메이션, 인포그래픽)이 필요해지면 이 엔진을 슬롯으로 붙이면 됩니다.
- `reverse-any-video`(유료)의 아이디어인 "레퍼런스의 모든 컷을 측정한다"는 직접 구현했습니다(`reference.py`).

## 3. 편집 이론·현업 자료 (웹 리서치)

주요 합의점 (여러 출처에서 반복):

- **3막 또는 5막 구조**가 시간순 나열보다 낫습니다. "2분짜리 구조화된 리캡이 5분짜리 시간순 하이라이트를 이긴다."
- **음악을 먼저 고르고 락**한 뒤 B롤을 거기에 맞춰 자릅니다. 컷은 박에 맞춥니다.
- 샷 길이는 대부분 **1–3초**, 하이라이트는 1–2초. 메인 1–3분, 소셜 30–60초. 버전을 나눕니다.
- **리액션 컷이 무대 컷보다 중요**합니다. 디테일(꽃, 음식, 명찰, 무대)을 챙깁니다.
- 인터뷰 사운드바이트는 3–5개를 보이스오버로 깔고 B롤로 덮습니다. 꼭 필요한 것만 남깁니다.
- 음악 전환점은 환호나 단체사진 같은 장면으로 가립니다(크라우드 사운드로 마스킹).
- 같은 길이로만 자르면 시청자가 컷을 예측해서 지루해집니다. 리듬에 변주가 필요합니다.
- 엔딩: 행사 로고 + "See you next year" CTA.

출처:

- [행사 스케치 영상, 어떻게 준비하면 좋을까? (오픈애즈)](https://www.openads.co.kr/content/contentDetail?contsId=20578)
- [편집 전략: 인터뷰 리듬과 브이로그 몽타주 리듬 (TILNOTE)](https://tilnote.io/en/pages/69eeb2c02b3c80648016d16b)
- [Event Recap Video: How to Film & Edit a Highlight Reel](https://videoeditingcompany.com/event-recap-video-production/)
- [Creating Event Recap Videos (Bonomotion)](https://bonomotion.com/capturing-event-recap-videos/)
- [How to make an event recap video from a day of footage](https://usenarrative.ai/blog/make-an-event-recap-video)
- [How to structure a wedding highlight film (RoughCut)](https://roughcut.com/blog/how-to-structure-wedding-highlight-film)
- [5 tips editing cinematic wedding highlight videos (PremiumBeat)](https://www.premiumbeat.com/blog/5-tips-editing-cinematic-wedding-highlight-videos)
- [Pacing and rhythm in editing (ProVideo Coalition)](https://www.provideocoalition.com/pacing-and-rhythm-in-editing/)
- [Is there a "language of music-video clips"? (arXiv)](https://ar5iv.labs.arxiv.org/html/2108.00970)
- [video-use (GitHub)](https://github.com/browser-use/video-use) / [HyperFrames (GitHub)](https://github.com/heygen-com/hyperframes) / [Remotion skills (GitHub)](https://github.com/remotion-dev/skills)
- [Claude로 숏폼 영상 편집을 맡기는 워크플로 (TILNOTE)](https://tilnote.io/pages/6af98989e798a84fdf823439.md)
- [자막 추출·교정·삽입 Claude Code 스킬 제작기 (GPTers)](https://www.gpters.org/dev/post/creation-claude-code-skills-DvK8nqN3N1BdE8T)

일부 페이지는 이 환경에서 본문을 직접 열 수 없어서 검색 요약에 근거했습니다. 숫자는 업계 통념 수준으로 받아들이고, 프리셋 값은 레퍼런스와 피드백으로 계속 보정합니다.

## 4. 이 저장소에서 직접 검증한 것

테스트 푸티지(OpenCV 샘플 + 인위적으로 만든 불량 클립)로 검증한 결과:

- **품질 필터**: 초점 나간 클립 → `blurry`, 흔들린 클립 → `shaky`로 정확히 제외
- **세로 영상**: 블러 배경 채움. 4:3은 크롭 채움
- **HDR**: 아이폰 HLG(HEVC 10bit) → SDR 톤매핑 정상
- **박자 분석**: 112 BPM 곡 → 111.99 BPM, 박 위치 오차 최대 9 ms (1프레임 미만). 120 BPM 곡 → 120.05 BPM
- **클라이맥스**: 곡의 실제 드롭 위치와 일치
- **렌더**: EDL 프레임 수와 렌더 프레임 수가 정확히 일치. 트루피크 -1 dBTP 이하 자동 보정
- **레퍼런스 분석**: 정답을 아는 영상으로 시험
  - 컷 89% 검출
  - BPM 111.97 (정답 112)
  - 컷 85%가 박에 맞음
  - 컷 오프셋 -1.12프레임 (정답 -1프레임) → "박보다 1프레임 앞 컷" 기법을 숫자로 다시 찾아냄
- **내보내기**: Premiere XML, FCPXML, OTIO, EDL 모두 다시 읽었을 때 길이와 컷 수가 일치
