"""sketchcut — footage → 스케치영상 초안 → 피드백 수정 루프를 위한 자동 편집 파이프라인.

모듈 구성
- workspace : 작업(job) 폴더 구조
- ingest    : Google Drive / 로컬 폴더에서 소스 수집, ffprobe 인벤토리, 프록시 생성
- analyze   : 클립별 품질(초점·흔들림·노출)·움직임·얼굴·오디오 이벤트 분석, 후보 구간 추출
- sheets    : Claude가 "직접 보는" 컨택트시트/리뷰 페이지 생성
- review    : review.yaml (Claude/사용자 주석) 관리
- music     : BGM 박자·마디·섹션·에너지 분석, 임시 가이드 음악 생성
- assemble  : 스타일 프리셋 + 음악 그리드 + 리뷰 → EDL(편집 결정 목록)
- edl       : EDL 스키마·버전 관리·수정 연산
- render    : EDL → 초안/최종 mp4 (프레임 정확, 30ms 오디오 페이드, 라우드니스 정규화)
- export    : Premiere/DaVinci/FCP용 XML·EDL·OTIO + 스토리보드
- reference : 레퍼런스 영상 → 스타일 프로파일(컷 리듬·트랜지션·색)
"""

__version__ = "0.1.0"
