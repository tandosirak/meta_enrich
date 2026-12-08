# 메타데이터 자동 보강 - 카카오 (`meta_enrich`)

비어 있는 도서 정보(ISBN·출판사·출간일·소개·표지)를 카카오 책 검색으로 백그라운드에서 천천히 채우는 BookOasis 플러그인입니다.

| 항목 | 값 |
|---|---|
| 플러그인 버전 | `1.0.0` |
| 플러그인 ID | `meta_enrich` (= 저장소 이름 = 설치 폴더 이름) |
| 유형 | 백그라운드 작업 |
| 필요한 것 | 카카오 REST API 키 ([Kakao Developers](https://developers.kakao.com)에서 무료 발급) |

## 무엇을 하나

- 일반 도서·소설 라이브러리만 봅니다(만화·웹툰 제외). 삭제되지 않았고 메타데이터 잠금이 아닌 책만.
- 정리한 제목이 정확히 같고, 작가가 있으면 작가까지 맞을 때만 적용합니다. 애매하면 건너뜁니다.
- **빈 칸만 채웁니다.** 이미 값이 있는 칸은 절대 덮어쓰지 않습니다.
- 하루 호출 한도를 지키고, 결과를 기록해 같은 책을 다시 묻지 않습니다(못 찾은 책은 30일 뒤 다시 시도).

## 설정

| 칸 | 설명 |
|---|---|
| 카카오 REST API 키 | 설정 화면에서 직접 입력. 키는 저장소에 들어 있지 않습니다 |
| 하루 최대 조회 수 | 기본 20,000 |
| 표지가 없으면 카카오 표지로 채우기 | 작은 이미지 주소로 채움 |

## 설치

- **플러그인게시판(plugin_board)**: [Git 저장소 URL 설치]에 `https://github.com/tandosirak/meta_enrich` 를 넣고 설치합니다. 업데이트도 플러그인게시판에서 됩니다.
- **직접**: 이 저장소를 BookOasis의 `plugins/metadata/meta_enrich/` 폴더로 받고 BookOasis를 다시 시작합니다.

  ```bash
  git clone https://github.com/tandosirak/meta_enrich <BookOasis 폴더>/plugins/metadata/meta_enrich
  ```

그 뒤 설정 > 플러그인 설정에서 켭니다.

## 라이선스

MIT. 자유롭게 쓰고 고치셔도 됩니다. 문제·제안은 GitHub Issues에 남겨 주세요.
