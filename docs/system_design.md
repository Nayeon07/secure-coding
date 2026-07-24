# 보안 중심 시스템 설계

## 1. 설계 목표

과제의 모든 필수 기능을 단일 Flask 애플리케이션으로 구현하되, 인증·인가·입력 검증·거래 무결성을 각 라우트에 산발적으로 중복하지 않고 공통 계층에서 강제한다.

## 2. 애플리케이션 구조

```text
secure-coding/
├─ market/
│  ├─ __init__.py          # 애플리케이션 팩토리와 보안 설정
│  ├─ extensions.py        # DB, CSRF, LoginManager, SocketIO, Limiter
│  ├─ models.py            # 데이터 모델과 제약조건
│  ├─ validators.py        # 공통 입력 검증
│  ├─ auth/                # 가입·로그인·로그아웃·비밀번호 변경
│  ├─ products/            # 상품 CRUD·검색·이미지
│  ├─ chat/                # 전체·1:1 채팅
│  ├─ reports/             # 신고·차단·검토
│  ├─ payments/            # 내부 포인트 송금
│  ├─ admin/               # 관리자 기능
│  ├─ templates/
│  └─ static/
├─ tests/
├─ docs/
├─ instance/               # 런타임 DB, Git 제외
├─ uploads/                # 검증된 업로드, Git 제외
├─ config.py
├─ run.py
└─ requirements.txt
```

## 3. 데이터 모델

### User

- `id`, `username`, `password_hash`, `bio`
- `role`: `USER` 또는 `ADMIN`
- `status`: `ACTIVE`, `SUSPENDED`, `DORMANT`
- `failed_login_count`, `locked_until`, 생성·수정 시각
- 사용자명은 정규화된 값에 UNIQUE 제약을 둔다.

### Product

- `id`, `seller_id`, `title`, `description`, `price`
- `image_name`, `status`: `ACTIVE`, `SOLD`, `BLOCKED`, `DELETED`
- 가격은 문자열이나 부동소수점이 아닌 최소 화폐 단위 정수로 저장한다.

### Report

- `id`, `reporter_id`, `target_type`, `target_id`, `reason`, `status`
- 동일 사용자의 동일 대상 중복 신고를 UNIQUE 제약으로 막는다.
- 임계치 도달 시 임시 차단하고 관리자가 승인·기각한다.

### Conversation / ConversationMember / Message

- 1:1 대화 참여자를 별도 멤버십으로 관리한다.
- 메시지 조회와 전송 전 모두 멤버십을 검사한다.
- 전체 채팅도 서버 세션의 사용자 ID를 작성자로 사용한다.

### Wallet / Transaction

- 사용자마다 지갑 하나를 두고 잔액은 음수가 될 수 없다.
- 송금은 출금·입금·거래기록을 하나의 DB 트랜잭션으로 처리한다.
- 송금 요청에는 재전송 방지용 idempotency key를 둔다.

### AuditLog

- 행위자, 행위, 대상 종류·ID, 결과, 시각을 기록한다.
- 비밀번호, 세션, CSRF 토큰, 메시지 전문 등 민감정보는 기록하지 않는다.

## 4. 접근통제 정책

| 자원/행위 | 비회원 | 일반 사용자 | 소유자 | 관리자 |
|---|---:|---:|---:|---:|
| 공개 상품 조회·검색 | 허용 | 허용 | 허용 | 허용 |
| 상품 등록 | 거부 | 허용 | 허용 | 허용 |
| 상품 수정·삭제 | 거부 | 거부 | 허용 | 허용 |
| 전체 채팅 | 거부 | 허용 | 허용 | 허용 |
| 1:1 대화 조회·전송 | 거부 | 참여자만 | 참여자만 | 신고 조사 시 제한적 조회 |
| 신고 제출 | 거부 | 허용 | 허용 | 허용 |
| 송금 | 거부 | 본인 지갑만 | 본인 지갑만 | 직접 잔액 조작 금지 |
| 사용자 정지·신고 처리 | 거부 | 거부 | 거부 | 허용 |

객체 ID를 알고 있다는 사실은 권한으로 간주하지 않는다. 모든 쓰기 요청과 비공개 조회에서 현재 사용자의 역할·소유권·멤버십을 다시 확인한다.

## 5. 주요 상태 전이

- 상품: `ACTIVE -> SOLD | BLOCKED | DELETED`, `BLOCKED -> ACTIVE | DELETED`
- 신고: `PENDING -> APPROVED | REJECTED`
- 사용자: `ACTIVE -> SUSPENDED | DORMANT`, 관리자 검토 후 `SUSPENDED -> ACTIVE`
- 송금: 요청 검증 후 단일 트랜잭션에서 `COMPLETED`; 실패 시 잔액 변경 없이 `FAILED`

허용 목록에 없는 상태 전이는 서버에서 거부한다.

## 6. 보안 경계와 위협 대응

- 브라우저 입력, URL 매개변수, Socket.IO payload, 업로드 파일은 모두 신뢰하지 않는다.
- CSRF 토큰과 POST/PUT/DELETE 의미를 적용해 상태 변경 요청을 보호한다.
- 비밀번호는 해시로만 저장하고 로그인 응답은 계정 존재 여부를 노출하지 않는다.
- 템플릿 자동 이스케이프를 유지하며 사용자 HTML을 허용하지 않는다.
- 파일은 이미지 헤더를 확인하고 웹 루트 밖에 무작위 이름으로 저장한다.
- 로그인·메시지·신고·송금에 서로 다른 빈도 제한을 적용한다.
- CSP와 기타 보안 헤더는 공통 응답 후처리에서 적용한다.

## 7. 테스트 가능성

- 애플리케이션 팩토리를 사용해 테스트마다 격리된 임시 SQLite DB를 주입한다.
- 서비스 함수는 성공뿐 아니라 권한 거부·유효성 실패·트랜잭션 롤백을 검증한다.
- 요구사항과 테스트는 `docs/requirements_traceability.md`의 ID로 연결한다.
