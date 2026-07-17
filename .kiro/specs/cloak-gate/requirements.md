# Requirements Document

## Introduction

**Cloak Gate** là một middleware (phần mềm trung gian) tương thích chuẩn OpenAI, đứng giữa ứng dụng của người dùng và các nhà cung cấp LLM (Large Language Model). Mục tiêu là bảo vệ API key khỏi cạn kiệt do giới hạn tần suất (rate limit), giảm chi phí token, giảm độ trễ, và tự động hóa quản trị ngữ cảnh (context) cùng RAG với chi phí vận hành phụ thuộc phần cứng thay vì phụ thuộc token API bên ngoài.

Nguyên tắc thiết kế cốt lõi:
- **Zero Code Change:** người dùng chỉ đổi `base_url` trong mã nguồn hiện có để trỏ về Cloak Gate.
- **Drop-in Infrastructure:** triển khai toàn bộ hệ thống bằng một lệnh `docker compose up`.
- **An toàn theo mặc định:** mọi request đi vào Cloak Gate phải được xác thực; provider key không bao giờ lộ ra phía client.

Tài liệu này chuẩn hóa lại đề xuất ban đầu (Tech Stack v2.0, 6 giai đoạn) theo chuẩn EARS và quy tắc chất lượng INCOSE. Một số điều chỉnh quan trọng so với bản gốc được bổ sung để đảm bảo tính khả thi và an toàn ở môi trường production: xác thực gateway bằng virtual key, tách biệt cache theo tenant, kiểm soát điều kiện an toàn của semantic cache, hỗ trợ streaming rõ ràng, và định dạng lỗi tương thích OpenAI.

## Glossary

- **Cloak_Gate**: Toàn bộ hệ thống middleware được mô tả trong tài liệu này.
- **API_Gateway**: Thành phần lõi nhận request HTTP tương thích chuẩn OpenAI và điều phối xử lý.
- **Router**: Thành phần chọn provider/key đích dựa trên trạng thái rate limit và cấu hình.
- **Provider**: Nhà cung cấp LLM bên ngoài (ví dụ: Groq, Google Gemini, OpenAI).
- **Provider_Key**: Khóa API dùng để gọi Provider, được lưu phía server và không lộ ra client.
- **Virtual_Key**: Khóa xác thực do Cloak_Gate cấp cho client để gọi vào API_Gateway.
- **Request_Collapser**: Thành phần gộp các request giống hệt nhau đang chờ xử lý (in-flight).
- **Semantic_Cache**: Bộ nhớ đệm ngữ nghĩa dựa trên vector nhúng của prompt.
- **Embedding_Engine**: Thành phần tạo vector nhúng chạy cục bộ trên CPU (FastEmbed).
- **Prompt_Compressor**: Thành phần nén prompt đầu vào để giảm số token.
- **Context_Worker**: Thành phần xử lý bất đồng bộ việc tóm tắt và quản lý cửa sổ ngữ cảnh.
- **RAG_Plugin**: Thành phần truy xuất tài liệu (Retrieval-Augmented Generation) dùng Qdrant.
- **Re_Ranker**: Thành phần chấm điểm lại các đoạn văn truy xuất được, chạy cục bộ.
- **Vector_DB**: Cơ sở dữ liệu vector (Qdrant) lưu embedding của tài liệu RAG.
- **Observability_Service**: Thành phần thu thập và phát metrics theo chuẩn Prometheus.
- **Alerting_Service**: Thành phần gửi cảnh báo qua webhook (Telegram/Discord).
- **Cosine_Similarity**: Độ tương đồng cosine giữa hai vector, giá trị trong khoảng [-1, 1].
- **Cache_Hit**: Trường hợp Semantic_Cache trả kết quả đã lưu thay vì gọi Provider.
- **Cache_Miss**: Trường hợp Semantic_Cache không tìm được mục phù hợp và phải gọi Provider.
- **Tenant**: Đơn vị cô lập dữ liệu, ánh xạ 1-1 với một Virtual_Key hoặc một nhóm Virtual_Key.
- **Config_File**: Tệp cấu hình khai báo Provider, Provider_Key, model, và tham số hệ thống.
- **Streaming_Response**: Phản hồi trả về từng phần theo giao thức Server-Sent Events (SSE).

## Requirements

### Requirement 1: Cổng API tương thích chuẩn OpenAI

**User Story:** Là một lập trình viên, tôi muốn gọi Cloak Gate bằng chính SDK OpenAI hiện có của mình, để tôi tích hợp mà không phải viết lại mã nguồn.

#### Acceptance Criteria

1. THE API_Gateway SHALL cung cấp endpoint `POST /v1/chat/completions` nhận request đúng định dạng OpenAI Chat Completions.
2. THE API_Gateway SHALL cung cấp endpoint `POST /v1/embeddings` nhận request đúng định dạng OpenAI Embeddings.
3. THE API_Gateway SHALL cung cấp endpoint `GET /v1/models` trả về danh sách các model đang được cấu hình và đang ở trạng thái khả dụng (health check gần nhất thành công), theo đúng cấu trúc response của OpenAI Models.
4. WHEN một request hợp lệ được gửi tới `POST /v1/chat/completions`, THE API_Gateway SHALL trả về mã HTTP 200 kèm response chứa đầy đủ các trường bắt buộc theo đặc tả OpenAI Chat Completions, sao cho một OpenAI SDK phân tích được response mà không phát sinh lỗi định dạng.
5. WHEN một request hợp lệ tới `POST /v1/chat/completions` có tham số `stream` bằng true, THE API_Gateway SHALL trả về response ở dạng luồng Server-Sent Events theo đúng định dạng streaming của OpenAI Chat Completions.
6. IF phần thân (body) của request không phân tích được thành JSON hợp lệ, THEN THE API_Gateway SHALL trả về mã lỗi HTTP 400 kèm đối tượng lỗi theo định dạng lỗi OpenAI.
7. IF phần thân request là JSON hợp lệ nhưng thiếu trường bắt buộc hoặc có trường sai kiểu dữ liệu theo đặc tả OpenAI, THEN THE API_Gateway SHALL trả về mã lỗi HTTP 400 kèm đối tượng lỗi theo định dạng lỗi OpenAI và SHALL không chuyển tiếp request tới nhà cung cấp LLM.
8. IF request chỉ định một model không nằm trong danh sách model khả dụng, THEN THE API_Gateway SHALL trả về mã lỗi HTTP kèm đối tượng lỗi theo định dạng lỗi OpenAI cho biết model không được hỗ trợ và SHALL không chuyển tiếp request tới nhà cung cấp LLM.

### Requirement 2: Xác thực và Virtual Key

**User Story:** Là quản trị viên hệ thống, tôi muốn mọi request vào gateway phải được xác thực bằng virtual key, để provider key không bị lạm dụng và không lộ ra phía client.

#### Acceptance Criteria

1. WHEN một request đến bất kỳ endpoint `/v1/*` mà không kèm header `Authorization`, hoặc header `Authorization` có giá trị rỗng, hoặc không tuân theo scheme `Bearer <token>` (thiếu tiền tố `Bearer`, sai định dạng, hoặc phần token rỗng), THE API_Gateway SHALL trả về mã lỗi HTTP 401 kèm đối tượng lỗi theo định dạng lỗi OpenAI, và SHALL không chuyển tiếp request tới bất kỳ Provider nào.
2. IF header `Authorization` chứa một Virtual_Key đúng định dạng `Bearer <token>` nhưng không tồn tại trong cấu hình, THEN THE API_Gateway SHALL trả về mã lỗi HTTP 401 kèm đối tượng lỗi theo định dạng lỗi OpenAI, và SHALL không chuyển tiếp request tới bất kỳ Provider nào.
3. IF header `Authorization` chứa một Virtual_Key tồn tại nhưng đang ở trạng thái bị thu hồi (revoked), bị vô hiệu hóa (disabled), hoặc đã hết hạn (expired), THEN THE API_Gateway SHALL trả về mã lỗi HTTP 401 kèm đối tượng lỗi theo định dạng lỗi OpenAI, và SHALL không chuyển tiếp request tới bất kỳ Provider nào.
4. THE API_Gateway SHALL loại bỏ Provider_Key khỏi mọi response, log, và metric trước khi trả về cho client, sao cho không có trường hợp nào giá trị Provider_Key xuất hiện trong các đầu ra này.
5. WHEN một request được xác thực thành công, THE API_Gateway SHALL gắn request đó với Tenant tương ứng của Virtual_Key trong toàn bộ quá trình xử lý cho tới khi trả về response.
6. WHERE cấu hình định nghĩa hạn mức số request cho một Virtual_Key trong một cửa sổ thời gian được cấu hình, WHEN số request đã xử lý của Virtual_Key đó trong cửa sổ thời gian hiện tại đạt tới hoặc vượt hạn mức, THE API_Gateway SHALL từ chối request bằng mã lỗi HTTP 429 kèm đối tượng lỗi theo định dạng lỗi OpenAI và chỉ dẫn về thời điểm client có thể thử lại, và SHALL không chuyển tiếp request tới bất kỳ Provider nào.

### Requirement 3: Định tuyến nhận biết Rate Limit

**User Story:** Là lập trình viên dùng nhiều free API key, tôi muốn gateway tự chọn key còn dư hạn mức, để tôi tránh lỗi 429 khi tải tăng đột biến.

#### Acceptance Criteria

1. THE Router SHALL duy trì cho từng Provider_Key một trạng thái hạn mức khả dụng ước lượng gồm số request còn lại (số nguyên không âm) và số token còn lại (số nguyên không âm), với giá trị khởi tạo bằng hạn mức cấu hình của Provider_Key đó khi Router chưa nhận được bất kỳ header hạn mức nào cho Provider_Key.
2. WHEN nhận được response từ Provider có chứa header `x-ratelimit-remaining-requests` hoặc `x-ratelimit-remaining-tokens`, THE Router SHALL cập nhật trạng thái hạn mức khả dụng ước lượng tương ứng của Provider_Key bằng đúng giá trị số nguyên không âm đọc từ header đó, trong vòng 1 giây kể từ khi nhận response.
3. WHEN gửi một request qua một Provider_Key và response cho request đó chưa trả về header hạn mức cập nhật, THE Router SHALL giảm số request còn lại ước lượng của Provider_Key đó đi 1 (không cho phép nhỏ hơn 0).
4. WHEN chọn Provider_Key cho một request, THE Router SHALL chọn Provider_Key có hạn mức khả dụng ước lượng cao nhất trong số các Provider_Key ánh xạ tới model được yêu cầu và không đang trong trạng thái cooldown; nếu có nhiều Provider_Key cùng giá trị cao nhất, THE Router SHALL chọn Provider_Key có thứ tự đăng ký cấu hình nhỏ nhất.
5. IF tất cả Provider_Key ánh xạ tới model được yêu cầu đều đang trong trạng thái cooldown hoặc có số request còn lại ước lượng bằng 0, THEN THE Router SHALL kích hoạt quy trình fallback được định nghĩa ở Requirement 4.
6. WHEN nhận được response lỗi 429 từ Provider ứng với một Provider_Key, THE Router SHALL đưa Provider_Key đó vào trạng thái cooldown trong khoảng thời gian cấu hình (mặc định 60 giây) và đặt số request còn lại ước lượng của Provider_Key đó về 0.
7. WHILE một Provider_Key đang trong trạng thái cooldown do đã nhận lỗi 429, THE Router SHALL loại Provider_Key đó khỏi tập ứng viên chọn lựa cho tới khi hết khoảng thời gian cooldown cấu hình (mặc định 60 giây).

### Requirement 4: Fallback động giữa các Provider

**User Story:** Là lập trình viên, tôi muốn khi một provider gặp sự cố thì gateway tự chuyển sang provider khác, để ứng dụng của tôi không bị gián đoạn.

#### Acceptance Criteria

1. THE Config_File SHALL cho phép khai báo, với mỗi tên model yêu cầu, một danh sách fallback có thứ tự gồm tối đa 10 cặp (Provider, model) thay thế, trong đó thứ tự khai báo xác định thứ tự thử ưu tiên.
2. IF một request tới Provider trả về lỗi HTTP 429 hoặc lỗi HTTP thuộc dải 5xx, THEN THE Router SHALL thử lại request đó với mục kế tiếp trong danh sách fallback.
3. IF một request tới Provider không nhận được phản hồi trong vòng 30 giây (timeout) hoặc gặp lỗi kết nối mạng, THEN THE Router SHALL thử lại request đó với mục kế tiếp trong danh sách fallback.
4. WHILE Router đang thực hiện fallback, THE Router SHALL thử tuần tự các mục fallback theo đúng thứ tự khai báo cho tới khi một mục trả về thành công (HTTP 2xx) hoặc danh sách fallback cạn kiệt.
5. IF toàn bộ danh sách fallback cạn kiệt mà không có mục nào trả về thành công, THEN THE API_Gateway SHALL trả về mã lỗi HTTP 502 kèm đối tượng lỗi theo định dạng lỗi OpenAI mô tả tất cả provider đã thất bại, và SHALL không làm thay đổi trạng thái phía client ngoài phản hồi lỗi này.
6. THE Router SHALL giới hạn tổng số lần thử fallback cho mỗi request theo giá trị cấu hình trong khoảng từ 1 đến 10 lần, với giá trị mặc định là 3 khi cấu hình không được khai báo.
7. IF danh sách fallback cho tên model yêu cầu không tồn tại hoặc rỗng trong Config_File, THEN THE Router SHALL không thực hiện fallback và SHALL trả về phản hồi lỗi gốc từ Provider đầu tiên.

### Requirement 5: Gộp request trùng lặp đang chờ xử lý (Request Collapsing)

**User Story:** Là quản trị viên, tôi muốn nhiều request giống hệt nhau gửi cùng lúc chỉ gọi provider một lần, để tiết kiệm token và giảm tải rate limit.

#### Acceptance Criteria

1. THE Request_Collapser SHALL tính một khóa băm (hash) từ Tenant, tên model, và nội dung request đã chuẩn hóa, trong đó chuẩn hóa bao gồm: loại bỏ khoảng trắng ở đầu và cuối mỗi trường văn bản, sắp xếp các khóa của đối tượng tham số theo thứ tự bảng chữ cái tăng dần, và loại bỏ các trường có giá trị null hoặc không được đặt.
2. WHILE một request có khóa băm X đang được xử lý bởi Provider, WHEN một request khác cùng Tenant có khóa băm X đến, THE Request_Collapser SHALL gắn request mới vào cùng phản hồi đang chờ thay vì gọi Provider lần nữa.
3. WHERE request có tham số làm cho kết quả không xác định (`temperature` lớn hơn 0, hoặc `n` lớn hơn 1), THE Request_Collapser SHALL không gộp request đó và SHALL chuyển tiếp trực tiếp tới Router.
4. WHERE request yêu cầu phản hồi dạng streaming, THE Request_Collapser SHALL không gộp request đó và SHALL chuyển tiếp trực tiếp tới Router.
5. WHEN phản hồi Provider hoàn tất cho một khóa băm đang được gộp, THE Request_Collapser SHALL phân phối cùng nội dung phản hồi đó tới mọi request đã gắn vào khóa băm, và SHALL giải phóng khóa băm đó khỏi tập hợp đang chờ xử lý.
6. IF request Provider của một khóa băm đang gộp thất bại, THEN THE Request_Collapser SHALL truyền cùng đối tượng lỗi đó tới mọi request đã gắn vào khóa băm, và SHALL giải phóng khóa băm đó khỏi tập hợp đang chờ xử lý.
7. IF Provider không trả về phản hồi hoàn chỉnh trong vòng 60 giây kể từ khi request được gửi tới Provider, THEN THE Request_Collapser SHALL truyền một đối tượng lỗi cho biết đã hết thời gian chờ tới mọi request đã gắn vào khóa băm, và SHALL giải phóng khóa băm đó khỏi tập hợp đang chờ xử lý.
8. IF số lượng khóa băm đang chờ xử lý đồng thời đạt 1000, THEN THE Request_Collapser SHALL không gộp request mới đến và SHALL chuyển tiếp trực tiếp tới Router.

### Requirement 6: Hỗ trợ Streaming (SSE)

**User Story:** Là lập trình viên xây dựng giao diện chat, tôi muốn nhận phản hồi theo dòng token, để người dùng thấy kết quả xuất hiện dần dần.

#### Acceptance Criteria

1. WHEN một request tới `POST /v1/chat/completions` có trường `stream` bằng `true`, THE API_Gateway SHALL trả về Streaming_Response theo giao thức Server-Sent Events tương thích định dạng chunk của OpenAI, với `Content-Type` là `text/event-stream`.
2. WHILE đang truyền một Streaming_Response, THE API_Gateway SHALL chuyển tiếp từng chunk từ Provider tới client theo đúng thứ tự nhận được, không thay đổi nội dung chunk và không gộp nhiều chunk thành một.
3. WHEN Provider gửi tín hiệu kết thúc luồng, THE API_Gateway SHALL gửi sự kiện `data: [DONE]` tới client rồi đóng luồng.
4. IF API_Gateway không nhận được chunk đầu tiên từ Provider trong vòng 30 giây kể từ khi gửi request tới Provider, THEN THE API_Gateway SHALL gửi một chunk lỗi theo định dạng lỗi OpenAI cho biết đã hết thời gian chờ chunk đầu tiên rồi đóng luồng, và KHÔNG gửi sự kiện `data: [DONE]`.
5. IF khoảng cách giữa hai chunk liên tiếp từ Provider vượt quá 60 giây khi đang stream, hoặc kết nối tới Provider bị ngắt giữa chừng, THEN THE API_Gateway SHALL gửi một chunk lỗi theo định dạng lỗi OpenAI cho biết luồng bị gián đoạn rồi đóng luồng, và KHÔNG gửi sự kiện `data: [DONE]`.
6. WHEN client ngắt kết nối trong khi Streaming_Response đang truyền, THE API_Gateway SHALL hủy request đang mở tới Provider và giải phóng tài nguyên liên quan trong vòng 5 giây.

### Requirement 7: Semantic Cache chi phí bằng 0

**User Story:** Là lập trình viên, tôi muốn các câu hỏi có ngữ nghĩa tương tự trả về kết quả đã lưu, để tôi tiết kiệm token và giảm độ trễ.

#### Acceptance Criteria

1. THE Embedding_Engine SHALL tạo vector nhúng cho prompt cục bộ trên CPU bằng FastEmbed mà không gọi bất kỳ Provider hoặc dịch vụ mạng bên ngoài nào.
2. WHEN một request đủ điều kiện cache đến, THE Semantic_Cache SHALL tính vector nhúng của prompt và tìm mục đã lưu có Cosine_Similarity cao nhất trong phạm vi Tenant của request, giới hạn chỉ xét các mục cache chưa hết hạn TTL.
3. IF Cosine_Similarity của mục lưu gần nhất lớn hơn hoặc bằng ngưỡng cấu hình (giá trị trong khoảng 0.0 đến 1.0, mặc định 0.92), THEN THE Semantic_Cache SHALL trả về kết quả đã lưu như một Cache_Hit mà không gọi Provider.
4. IF Cosine_Similarity của mục lưu gần nhất nhỏ hơn ngưỡng cấu hình hoặc không tìm thấy mục nào trong phạm vi Tenant, THEN THE Semantic_Cache SHALL coi request là Cache_Miss, chuyển tiếp request tới Provider, và ghi kết quả trả về vào cache trong phạm vi Tenant của request.
5. THE Semantic_Cache SHALL chỉ tìm và ghi các mục cache thuộc cùng Tenant với request để tránh rò rỉ dữ liệu giữa các Tenant.
6. WHERE request có tham số làm cho kết quả không xác định (ví dụ `temperature` lớn hơn 0) hoặc có trường `stream` bằng `true`, THE Semantic_Cache SHALL bỏ qua việc đọc và ghi cache cho request đó và chuyển tiếp request trực tiếp tới Provider.
7. THE Semantic_Cache SHALL gán thời gian sống (TTL) cấu hình (giá trị dương tính bằng giây, mặc định 3600 giây) cho mỗi mục cache và SHALL loại bỏ mục đã hết hạn khỏi kết quả tìm kiếm.
8. IF kho lưu trữ cache (Redis) không truy cập được hoặc Embedding_Engine không tạo được vector nhúng, THEN THE Semantic_Cache SHALL coi request là Cache_Miss, chuyển tiếp request tới Provider, và ghi nhận sự kiện lỗi vào metrics mà không làm gián đoạn việc xử lý request.
9. WHEN xảy ra Cache_Hit, THE Observability_Service SHALL ghi nhận sự kiện Cache_Hit đó vào metrics.

### Requirement 8: Nén Prompt thích ứng

**User Story:** Là lập trình viên, tôi muốn giảm số token đầu vào một cách an toàn, để tiết kiệm chi phí mà không làm sai lệch ý nghĩa prompt.

#### Acceptance Criteria

1. WHERE tính năng nén được bật cho một request, THE Prompt_Compressor SHALL áp dụng bộ lọc heuristic trên CPU để thu gọn mọi chuỗi khoảng trắng liên tiếp (dấu cách, tab, xuống dòng) thành một khoảng trắng đơn, loại bỏ khoảng trắng ở đầu và cuối prompt, và chuẩn hóa định dạng JSON/Markdown bằng cách loại bỏ khoảng trắng và ký tự xuống dòng dư thừa nằm ngoài nội dung có nghĩa.
2. WHILE thực hiện nén, THE Prompt_Compressor SHALL giữ nguyên không thay đổi từng ký tự đối với nội dung nằm trong các khối mã (code block) và các chuỗi được bao bởi dấu ngoặc kép.
3. WHERE người dùng bật cờ nén sâu VÀ phần cứng có ít nhất một GPU ở trạng thái khả dụng, THE Prompt_Compressor SHALL áp dụng nén dựa trên perplexity (LLMLingua) sao cho số token sau nén không thấp hơn 50% số token gốc.
4. WHEN Prompt_Compressor hoàn tất nén một prompt, THE Observability_Service SHALL ghi nhận vào metrics số token trước khi nén, số token sau khi nén và tỷ lệ nén đạt được (số token sau nén chia số token gốc).
5. IF quá trình nén phát sinh lỗi, THEN THE Prompt_Compressor SHALL chuyển tiếp prompt gốc chưa nén tới Router mà không làm thay đổi nội dung prompt gốc và ghi nhận sự kiện lỗi vào metrics.
6. IF số token sau khi nén thấp hơn 50% số token gốc (vượt ngưỡng an toàn về tỷ lệ nén), THEN THE Prompt_Compressor SHALL loại bỏ kết quả đã nén và chuyển tiếp prompt gốc chưa nén tới Router.
7. IF quá trình nén một prompt không hoàn tất trong vòng 5 giây, THEN THE Prompt_Compressor SHALL hủy tác vụ nén và chuyển tiếp prompt gốc chưa nén tới Router.

### Requirement 9: Context Worker lai (Summary + K-Recent)

**User Story:** Là lập trình viên xây dựng chatbot hội thoại dài, tôi muốn gateway tự quản lý cửa sổ ngữ cảnh, để mô hình giữ được mạch hội thoại mà không vượt giới hạn token.

#### Acceptance Criteria

1. WHEN tổng số token của lịch sử hội thoại trong một request vượt ngưỡng token cấu hình (mặc định 2000 token, phạm vi cấu hình từ 500 đến 32000 token), THE Context_Worker SHALL tóm tắt các tin nhắn cũ (là các tin nhắn nằm ngoài K tin nhắn gần nhất) và giữ lại đúng K tin nhắn gần nhất theo giá trị K cấu hình (mặc định 6 tin nhắn, phạm vi cấu hình từ 1 đến 50 tin nhắn).
2. THE Context_Worker SHALL đưa tác vụ tóm tắt vào hàng đợi của message broker để xử lý bất đồng bộ, sao cho thao tác đưa vào hàng đợi hoàn tất trong tối đa 100 ms và luồng xử lý request chính không bị chặn chờ kết quả tóm tắt.
3. WHEN gửi request tới model chính sau khi tác vụ tóm tắt hoàn tất, THE API_Gateway SHALL dựng prompt gồm ba phần theo đúng thứ tự sau: (1) phần tóm tắt lịch sử, (2) K tin nhắn gần nhất, (3) câu hỏi mới.
4. IF tác vụ tóm tắt thất bại hoặc chưa hoàn tất tại thời điểm dựng prompt, THEN THE Context_Worker SHALL dùng lịch sử hội thoại được cắt bớt sao cho tổng số token không vượt ngưỡng token cấu hình (mặc định 2000 token) thay cho phần tóm tắt, ưu tiên giữ lại các tin nhắn gần nhất, và tiếp tục xử lý request.
5. IF tác vụ tóm tắt không hoàn tất trong thời gian chờ cấu hình (mặc định 10 giây, phạm vi cấu hình từ 1 đến 60 giây), THEN THE Context_Worker SHALL đánh dấu tác vụ tóm tắt đó là thất bại và ghi nhận chỉ báo lỗi cho biết tóm tắt đã quá thời gian chờ.
6. WHEN tác vụ tóm tắt hoàn tất thành công, THE Context_Worker SHALL lưu phần tóm tắt để tái sử dụng cho các request kế tiếp trong cùng phiên hội thoại mà không kích hoạt lại tóm tắt cho đến khi lịch sử hội thoại vượt ngưỡng token cấu hình lần tiếp theo.

### Requirement 10: RAG Plugin doanh nghiệp với Qdrant và Re-ranker cục bộ

**User Story:** Là lập trình viên, tôi muốn nạp tài liệu và truy xuất đoạn văn liên quan nhất, để mô hình trả lời dựa trên dữ liệu riêng của tôi.

#### Acceptance Criteria

1. WHEN người dùng nạp một tài liệu có định dạng được hỗ trợ (PDF, DOCX, TXT, Markdown) và kích thước không vượt quá 50 MB, THE RAG_Plugin SHALL chia tài liệu thành các đoạn (chunk) với kích thước mặc định 512 token và phần chồng lấp 64 token, tạo vector nhúng bằng Embedding_Engine cục bộ, và lưu vào Vector_DB (Qdrant) trong phạm vi Tenant tương ứng.
2. WHEN một truy vấn RAG được thực hiện, THE RAG_Plugin SHALL truy xuất tối đa 20 đoạn ứng viên từ Vector_DB (Qdrant) chỉ trong phạm vi Tenant của truy vấn.
3. WHEN đã có tập đoạn ứng viên, THE Re_Ranker (bge-reranker-base qua ONNX) SHALL chấm điểm lại cục bộ và chọn tối đa số đoạn hàng đầu theo giá trị cấu hình, với giá trị mặc định là 3 đoạn.
4. WHEN Re_Ranker đã chọn xong các đoạn hàng đầu, THE RAG_Plugin SHALL chèn các đoạn được chọn vào ngữ cảnh gửi tới model chính.
5. IF Vector_DB (Qdrant) không truy cập được khi thực hiện truy vấn, THEN THE RAG_Plugin SHALL trả về đối tượng lỗi theo định dạng lỗi OpenAI mô tả sự cố truy xuất và không chèn bất kỳ đoạn nào vào ngữ cảnh.
6. IF tài liệu được nạp có định dạng không thuộc danh sách được hỗ trợ (PDF, DOCX, TXT, Markdown) hoặc kích thước vượt quá 50 MB, THEN THE RAG_Plugin SHALL từ chối nạp tài liệu, trả về đối tượng lỗi theo định dạng lỗi OpenAI mô tả nguyên nhân từ chối, và không lưu bất kỳ vector nào vào Vector_DB.
7. IF việc tạo vector nhúng bằng Embedding_Engine cục bộ thất bại đối với một tài liệu, THEN THE RAG_Plugin SHALL hủy bỏ toàn bộ quá trình nạp của tài liệu đó, trả về đối tượng lỗi theo định dạng lỗi OpenAI mô tả sự cố tạo vector, và không lưu đoạn nào của tài liệu đó vào Vector_DB.

### Requirement 11: Observability (Metrics)

**User Story:** Là quản trị viên, tôi muốn theo dõi token tiết kiệm, tỷ lệ cache hit, và lỗi 429, để tôi đánh giá hiệu quả vận hành hệ thống.

#### Acceptance Criteria

1. WHEN nhận được yêu cầu HTTP GET tại endpoint `/metrics`, THE Observability_Service SHALL phản hồi toàn bộ các metric theo định dạng phơi bày (exposition format) chuẩn Prometheus trong vòng 1000 ms tính từ khi nhận yêu cầu.
2. WHEN một lần tra cứu cache kết thúc với kết quả hit, THE Observability_Service SHALL tăng thêm đúng 1 đơn vị vào metric đếm có nhãn phân biệt giá trị "hit".
3. WHEN một lần tra cứu cache kết thúc với kết quả miss, THE Observability_Service SHALL tăng thêm đúng 1 đơn vị vào metric đếm có nhãn phân biệt giá trị "miss".
4. WHEN nhận được một lỗi HTTP mã 429 từ một Provider, THE Observability_Service SHALL tăng thêm đúng 1 đơn vị vào metric đếm lỗi 429 có nhãn định danh đúng Provider đã gửi lỗi.
5. THE Observability_Service SHALL phát metric tổng số token đã tiết kiệm dưới dạng số nguyên không âm và đơn điệu không giảm, có nhãn phân biệt nguồn tiết kiệm với hai giá trị hợp lệ là "nén prompt" và "cache hit".
6. WHEN hoàn tất xử lý một request tới một Provider, THE Observability_Service SHALL ghi nhận độ trễ xử lý request (đo bằng mili-giây) vào metric histogram có nhãn định danh đúng Provider tương ứng.
7. IF việc thu thập hoặc cập nhật một metric riêng lẻ thất bại, THEN THE Observability_Service SHALL tiếp tục luồng xử lý request chính mà không gián đoạn và không trả về lỗi cho client.
8. THE Cloak_Gate SHALL kèm sẵn một tệp cấu hình Grafana Dashboard hiển thị đầy đủ các metric được định nghĩa ở các tiêu chí 2 tới 6.

### Requirement 12: Cảnh báo (Alerting)

**User Story:** Là quản trị viên trực hệ thống, tôi muốn nhận cảnh báo khi một provider gặp lỗi nhiều, để tôi xử lý sự cố kịp thời.

#### Acceptance Criteria

1. WHEN tỷ lệ lỗi của một Provider đạt hoặc vượt ngưỡng cấu hình (mặc định 50%), được tính trên tối thiểu 20 yêu cầu trong cửa sổ thời gian cấu hình (mặc định 5 phút), THE Alerting_Service SHALL gửi một thông điệp cảnh báo tới webhook Telegram hoặc Discord đã cấu hình trong vòng 10 giây kể từ thời điểm phát hiện.
2. WHEN gửi cảnh báo, THE Alerting_Service SHALL bao gồm tên Provider, tỷ lệ lỗi đo được tính theo phần trăm, số yêu cầu đã quan sát, khoảng thời gian quan sát, và dấu thời gian phát hiện trong nội dung cảnh báo.
3. IF việc gửi tới webhook thất bại, THEN THE Alerting_Service SHALL ghi lỗi gửi cảnh báo vào log và thử lại tối đa theo số lần cấu hình (mặc định 3 lần) với khoảng cách giữa các lần thử là khoảng thời gian cấu hình (mặc định 30 giây).
4. IF tất cả các lần thử lại đều thất bại, THEN THE Alerting_Service SHALL ghi vào log một chỉ báo đã hết số lần thử cho sự kiện cảnh báo đó và dừng gửi tiếp sự kiện cảnh báo đó.
5. WHERE cấu hình bật khoảng lặng cảnh báo (cooldown), THE Alerting_Service SHALL không gửi cảnh báo trùng lặp cho cùng một Provider trong khoảng lặng cấu hình (mặc định 15 phút) tính từ thời điểm cảnh báo gần nhất được gửi thành công.

### Requirement 13: Cấu hình và Quản lý bí mật

**User Story:** Là quản trị viên, tôi muốn khai báo provider, key, và tham số hệ thống ở một nơi, để tôi triển khai và điều chỉnh mà không sửa mã nguồn.

#### Acceptance Criteria

1. THE Config_File SHALL cho phép khai báo danh sách Provider, Provider_Key, ánh xạ model, ngưỡng cache, ngưỡng nén, và tham số Context_Worker.
2. WHEN Cloak_Gate khởi động, THE Cloak_Gate SHALL nạp Provider_Key từ biến môi trường hoặc tệp bí mật thay vì nhúng trực tiếp trong mã nguồn.
3. IF Config_File thiếu trường bắt buộc hoặc sai định dạng khi khởi động, THEN THE Cloak_Gate SHALL dừng quá trình khởi động, không mở cổng phục vụ request, và ghi một thông điệp lỗi nêu rõ tên trường bị thiếu hoặc sai định dạng mà không in ra giá trị bí mật.
4. IF một Provider_Key được tham chiếu trong Config_File nhưng không tìm thấy giá trị tương ứng trong biến môi trường hoặc tệp bí mật khi khởi động, THEN THE Cloak_Gate SHALL dừng quá trình khởi động và ghi một thông điệp lỗi nêu rõ tên khóa bị thiếu mà không in ra giá trị bí mật.
5. WHEN nhận request tới `GET /health`, THE Cloak_Gate SHALL trả về trong vòng 2 giây trạng thái "sẵn sàng" nếu tất cả phụ thuộc bắt buộc (API_Gateway, Redis, Vector_DB, và message broker) đang kết nối được, hoặc trạng thái "không sẵn sàng" kèm danh sách phụ thuộc bị lỗi nếu có ít nhất một phụ thuộc bắt buộc không kết nối được.

### Requirement 14: Đóng gói Docker

**User Story:** Là lập trình viên, tôi muốn triển khai toàn bộ hệ thống bằng một lệnh, để tôi có ngay hạ tầng chịu tải mà không cấu hình thủ công từng dịch vụ.

#### Acceptance Criteria

1. THE Cloak_Gate SHALL cung cấp một tệp `docker-compose.yml` khai báo bốn dịch vụ API_Gateway, Redis, Vector_DB, và message broker, trong đó mỗi dịch vụ được gán tên định danh duy nhất và ảnh (image) tương ứng.
2. WHEN người dùng chạy `docker compose up`, THE Cloak_Gate SHALL khởi động toàn bộ bốn dịch vụ và làm cho API_Gateway sẵn sàng nhận request trên cổng được cấu hình trong vòng tối đa 120 giây.
3. THE Cloak_Gate SHALL định nghĩa một volume bền vững riêng cho Redis và một volume bền vững riêng cho Vector_DB, sao cho toàn bộ dữ liệu đã ghi vẫn truy xuất được sau khi container bị dừng và khởi động lại.
4. THE Cloak_Gate SHALL định nghĩa healthcheck cho Redis, Vector_DB, và message broker, và cấu hình API_Gateway chỉ khởi động sau khi cả ba dịch vụ phụ thuộc này đạt trạng thái healthy.
5. WHEN một dịch vụ báo trạng thái không healthy hoặc dừng bất thường, THE Cloak_Gate SHALL tự động khởi động lại dịch vụ đó theo chính sách restart đã cấu hình, tối đa 3 lần liên tiếp.
6. IF một dịch vụ phụ thuộc bắt buộc không đạt trạng thái healthy trong vòng 120 giây, THEN THE API_Gateway SHALL trả về mã trạng thái không sẵn sàng qua endpoint `GET /health` kèm chỉ báo dịch vụ phụ thuộc nào bị lỗi, và không tiếp nhận request nghiệp vụ.

### Requirement 15: Xử lý lỗi chuẩn hóa

**User Story:** Là lập trình viên, tôi muốn mọi lỗi trả về có cùng định dạng như OpenAI, để mã xử lý lỗi hiện có của tôi hoạt động không cần sửa.

#### Acceptance Criteria

1. WHEN API_Gateway trả về bất kỳ phản hồi lỗi nào, THE API_Gateway SHALL bao bọc lỗi trong một đối tượng gốc `error` tương thích định dạng lỗi của OpenAI, gồm các trường `message`, `type`, `param` và `code` (trong đó `param` và `code` có thể mang giá trị null khi không áp dụng).
2. WHEN API_Gateway trả về bất kỳ phản hồi lỗi nào, THE API_Gateway SHALL đặt mã trạng thái HTTP của phản hồi khớp với loại lỗi được mô tả trong đối tượng `error`.
3. IF một request tham chiếu tới một model không có trong ánh xạ cấu hình, THEN THE API_Gateway SHALL trả về mã trạng thái HTTP 404 kèm đối tượng `error` mô tả model không tồn tại, và SHALL không gửi bất kỳ request nào tới Provider.
4. IF một lỗi nội bộ không được xử lý tường minh xảy ra, THEN THE API_Gateway SHALL trả về mã trạng thái HTTP 500 kèm đối tượng `error`, và SHALL không để lộ Provider_Key, dấu vết ngăn xếp (stack trace) hoặc bất kỳ thông tin cấu hình nội bộ nào trong nội dung phản hồi.
5. WHEN một Provider phía trên (upstream) trả về phản hồi lỗi, THE API_Gateway SHALL ánh xạ lỗi đó sang đối tượng `error` định dạng OpenAI, giữ nguyên mã trạng thái HTTP mà Provider trả về, và SHALL không để lộ Provider_Key trong nội dung phản hồi.
6. WHEN API_Gateway trả về bất kỳ phản hồi lỗi nào, THE API_Gateway SHALL đính kèm định danh request (request id) tương ứng để phục vụ truy vết.
